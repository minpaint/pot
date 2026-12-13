from datetime import date, timedelta
from functools import wraps
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST
from django.db import transaction
from django.core.paginator import Paginator
from django.db.models import Count, Exists, Max, Min, OuterRef, Q
from django.db.models.functions import Coalesce
import zipfile
from io import BytesIO

from . import documents, ot_documents
from .forms import (
    ActForm, ContractForm, ContractorForm, ContractTemplateForm, CustomerProfileForm,
    contractor_queryset, user_organizations,
)
from directory.models import Position
from .models import Act, Contract, ContractorMedical, ContractTemplate, CustomerProfile

UPCOMING_DAYS = 14


def gpd_access(view):
    """Раздел доступен суперпользователю и пользователям с правом access_gpd."""
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.has_perm('alfa_contracts.access_gpd'):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapped


def user_contracts(request):
    """Договоры только тех организаций, к которым у пользователя есть доступ."""
    return Contract.objects.filter(organization__in=user_organizations(request.user))


STATE_FILTERS = [
    ('overdue', 'Срок работ истёк'),
    ('upcoming', 'Заканчиваются за 14 дней'),
    ('active', 'Действуют'),
    ('planned', 'Ещё не начались'),
    ('signed', 'Все заключённые'),
    ('draft', 'Черновики'),
    ('terminated', 'Расторгнутые'),
]


def filter_by_state(contracts, state, today):
    soon = today + timedelta(days=UPCOMING_DAYS)
    signed = contracts.filter(status='signed')
    return {
        'overdue': lambda: signed.filter(end_date__lt=today),
        'upcoming': lambda: signed.filter(end_date__gte=today, end_date__lte=soon),
        'active': lambda: signed.filter(start_date__lte=today, end_date__gte=today),
        'planned': lambda: signed.filter(start_date__gt=today),
        'signed': lambda: signed,
        'draft': lambda: contracts.filter(status='draft'),
        'terminated': lambda: contracts.filter(status='terminated'),
    }.get(state, lambda: contracts)()


def parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


@gpd_access
def index(request):
    today = timezone.localdate()
    organizations = user_organizations(request.user)
    contracts = (
        user_contracts(request).select_related('organization', 'contract_template')
        .annotate(acts_count=Count('acts')).order_by('end_date', 'contractor_name', 'pk')
    )

    f = {
        'q': request.GET.get('q', '').strip(),
        'counterparty': request.GET.get('counterparty', '').strip(),
        'status': request.GET.get('status', ''),
        'period_from': parse_date(request.GET.get('period_from')),
        'period_to': parse_date(request.GET.get('period_to')),
        'acts': request.GET.get('acts', ''),
    }
    # Счётчики — по всем договорам пользователя, без фильтров
    totals = {key: filter_by_state(contracts, key, today).count() for key in ('overdue', 'upcoming', 'active', 'draft')}

    if f['q']:
        contracts = contracts.filter(
            Q(contractor_name__icontains=f['q']) | Q(number__icontains=f['q'])
            | Q(personal_id__icontains=f['q']) | Q(phone__icontains=f['q'])
        )
    if f['counterparty']:
        contracts = contracts.filter(contract_template__counterparty=f['counterparty'])
    contracts = filter_by_state(contracts, f['status'], today)
    # Пересечение периода работ с указанным интервалом
    if f['period_from']:
        contracts = contracts.filter(end_date__gte=f['period_from'])
    if f['period_to']:
        contracts = contracts.filter(start_date__lte=f['period_to'])
    if f['acts'] == 'without':
        contracts = contracts.filter(acts_count=0)
    elif f['acts'] == 'with':
        contracts = contracts.filter(acts_count__gt=0)

    page = Paginator(contracts, 50).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    has_filters = any(f.values())
    return render(request, 'alfa_contracts/index.html', {
        'page': page, 'contracts': page.object_list, 'totals': totals, 'f': f,
        'organizations': organizations, 'counterparties': ContractTemplate.objects.filter(
            organization__in=organizations, kind=ContractTemplate.KIND_CONTRACT,
        ).exclude(counterparty='').order_by('counterparty').values_list('counterparty', flat=True).distinct(),
        'state_filters': STATE_FILTERS, 'querystring': params.urlencode(),
        'has_filters': has_filters,
        'show_organization': len(organizations) > 1, 'active_tab': 'contracts',
    })


@gpd_access
def contract_edit(request, pk=None):
    contract = get_object_or_404(user_contracts(request), pk=pk) if pk else None
    # Для нового договора подставляем организацию из общего селектора в шапке
    initial = {}
    selected_org = request.session.get('selected_org_id')
    if not contract and selected_org and user_organizations(request.user).filter(pk=selected_org).exists():
        initial['organization'] = selected_org
    preset = request.GET.get('employee')
    if not contract and preset and preset.isdigit():
        employee = contractor_queryset(user_organizations(request.user)).filter(pk=preset).first()
        if employee:
            initial.update(employee=employee.pk, organization=employee.organization_id)
    form = ContractForm(request.POST or None, instance=contract, initial=initial, user=request.user)
    if request.method == 'POST' and form.is_valid():
        contract = form.save()
        messages.success(request, 'Договор сохранён.')
        return redirect('gpd:detail', pk=contract.pk)
    return render(request, 'alfa_contracts/contract_form.html', {
        'form': form, 'title': 'Договор подряда', 'contract': contract,
        'autofill': form.autofill_data(), 'templates_data': form.templates_data(),
        'positions_data': form.positions_data(),
        'rates_data': form.rates_data(),
        'show_organization': len(form.organizations) > 1,
    })


@gpd_access
@require_POST
def contractor_save(request):
    form = ContractorForm(request.POST, user=request.user)
    if not form.is_valid():
        errors = [error for field_errors in form.errors.values() for error in field_errors]
        return JsonResponse({'error': ' '.join(errors)}, status=400)
    with transaction.atomic():
        employee, created = form.save()
    return JsonResponse({
        'id': employee.pk,
        'label': str(employee),
        'created': created,
        'autofill': ContractForm(user=request.user).autofill_data()[str(employee.pk)],
    })


@gpd_access
def detail(request, pk):
    contract = get_object_or_404(user_contracts(request), pk=pk)
    return render(request, 'alfa_contracts/detail.html', {
        'contract': contract, 'missing': missing_setup(contract.organization),
    })


def missing_setup(organization):
    """Чего не хватает организации, чтобы выгружать документы."""
    missing = []
    if not CustomerProfile.objects.filter(organization=organization).exists():
        missing.append('реквизиты заказчика')
    if not ContractTemplate.objects.filter(
        organization=organization, kind=ContractTemplate.KIND_ACT, is_active=True,
    ).exists():
        missing.append('образец акта')
    return missing


def act_template(organization, contract_template=None):
    """Образец акта: привязанный к виду договора, иначе эталонный (без привязки) организации."""
    acts = ContractTemplate.objects.filter(
        organization=organization, kind=ContractTemplate.KIND_ACT, is_active=True,
    ).order_by('-updated_at')
    if contract_template:
        own = acts.filter(for_contract=contract_template).first()
        if own:
            return own
    return acts.filter(for_contract=None).first()


@gpd_access
def act_create(request, pk, act_pk=None):
    contract = get_object_or_404(user_contracts(request), pk=pk)
    act = get_object_or_404(Act, pk=act_pk, contract=contract) if act_pk else None
    form = ActForm(
        request.POST or None, instance=act,
        initial=None if act else ActForm.initial_for(contract, timezone.localdate()),
    )
    if request.method == 'POST' and form.is_valid():
        act = form.save(commit=False)
        act.contract = contract
        act.save()
        messages.success(request, 'Акт сохранён.')
        return redirect('gpd:detail', pk=pk)
    return render(request, 'alfa_contracts/form.html', {
        'form': form, 'title': 'Акт выполненных работ', 'contract': contract,
        'shift_rate': '' if contract.gross is None else str(contract.gross),
    })


def document_response(filename, template, values):
    response = HttpResponse(
        documents.render(template, values),
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    response['Content-Disposition'] = content_disposition_header(True, filename)
    response['Cache-Control'] = 'private, no-store'
    return response


def setup_problem(request, contract, template):
    """Сообщение и возврат к договору, если документ нельзя собрать."""
    if not CustomerProfile.objects.filter(organization=contract.organization).exists():
        messages.error(request, 'Заполните реквизиты заказчика в разделе «Настройки».')
    elif not template:
        messages.error(request, 'Для документа не выбран образец Word. Загрузите его в разделе «Настройки».')
    else:
        return None
    return redirect('gpd:detail', pk=contract.pk)


@gpd_access
def contract_document(request, pk):
    contract = get_object_or_404(user_contracts(request).select_related('contract_template'), pk=pk)
    problem = setup_problem(request, contract, contract.contract_template)
    if problem:
        return problem
    values = documents.contract_values(contract, contract.organization.gpd_customer)
    return document_response('Договор.docx', contract.contract_template, values)


@gpd_access
def act_document(request, pk):
    act = get_object_or_404(
        Act.objects.select_related('contract__organization').filter(contract__in=user_contracts(request)), pk=pk,
    )
    template = act_template(act.contract.organization, act.contract.contract_template)
    problem = setup_problem(request, act.contract, template)
    if problem:
        return problem
    values = documents.act_values(act, act.contract.organization.gpd_customer)
    return document_response('Акт.docx', template, values)


def settings_organization(request):
    """Организация страницы настроек: ?org=, затем общий селектор в шапке, затем первая доступная."""
    organizations = user_organizations(request.user)
    for candidate in (request.GET.get('org'), request.POST.get('org'), request.session.get('selected_org_id')):
        if candidate and str(candidate).isdigit():
            found = organizations.filter(pk=candidate).first()
            if found:
                return organizations, found
    return organizations, organizations.first()


@gpd_access
def settings_view(request):
    organizations, organization = settings_organization(request)
    if not organization:
        raise PermissionDenied
    profile = CustomerProfile.objects.filter(organization=organization).first()
    if not profile:
        profile = CustomerProfile(organization=organization, name=organization.full_name_ru)
    form = CustomerProfileForm(request.POST or None, instance=profile)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Реквизиты заказчика сохранены.')
        return redirect(f"{reverse('gpd:settings')}?org={organization.pk}")
    return render(request, 'alfa_contracts/settings.html', {
        'form': form, 'organization': organization, 'organizations': organizations,
        'show_organization': len(organizations) > 1, 'profile_saved': bool(profile.pk),
        'active_tab': 'templates',
        'templates': ContractTemplate.objects.filter(organization=organization).select_related(
            'for_contract',
        ).annotate(used=Count('contracts')),
        'variable_groups': [
            ('Заказчик (из реквизитов выше) — в договорах и актах', documents.CUSTOMER_VARIABLES),
            ('Договор', documents.CONTRACT_VARIABLES),
            ('Акт', documents.ACT_VARIABLES),
        ],
    })


def user_templates(request):
    return ContractTemplate.objects.filter(organization__in=user_organizations(request.user))


@gpd_access
def template_edit(request, pk=None):
    if pk:
        template = get_object_or_404(user_templates(request), pk=pk)
        organization = template.organization
    else:
        _, organization = settings_organization(request)
        if not organization:
            raise PermissionDenied
        template = ContractTemplate(organization=organization)
        if request.GET.get('kind') == ContractTemplate.KIND_ACT:
            template.kind = ContractTemplate.KIND_ACT
            template.name = 'Акт выполненных работ'
    form = ContractTemplateForm(request.POST or None, request.FILES or None, instance=template)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Образец сохранён.')
        return redirect(f"{reverse('gpd:settings')}?org={organization.pk}")
    return render(request, 'alfa_contracts/template_form.html', {
        'form': form, 'template': template, 'organization': organization,
    })


@gpd_access
def template_file(request, pk):
    template = get_object_or_404(user_templates(request), pk=pk)
    response = FileResponse(template.file.open('rb'), as_attachment=True, filename=f'{template.name}.docx')
    response['Cache-Control'] = 'private, no-store'
    return response


MEDICAL_SOON_DAYS = 30


REQUISITE_LABELS = [
    ('personal_id', 'идентификационный номер'),
    ('bank_account', 'расчётный счёт'),
    ('place_of_residence', 'адрес'),
    ('phone', 'телефон'),
]


def missing_requisites(employee):
    """Реквизиты для договора, которых нет в карточке подрядчика."""
    return [label for name, label in REQUISITE_LABELS if not getattr(employee, name)]


def medical_state(next_date, today):
    """(код для бейджа, подпись) состояния медосмотра подрядчика."""
    if not next_date:
        return 'muted', 'не пройден'
    if next_date < today:
        return 'overdue', f'просрочен с {next_date:%d.%m.%Y}'
    if next_date <= today + timedelta(days=MEDICAL_SOON_DAYS):
        return 'upcoming', f'до {next_date:%d.%m.%Y}'
    return 'active', f'до {next_date:%d.%m.%Y}'


def current_contracts(employees, today):
    """Для каждого подрядчика — действующий договор, а если его нет, последний по сроку."""
    result = {}
    contracts = Contract.objects.filter(employee__in=employees).select_related('contract_template').order_by('end_date')
    for contract in contracts:
        active = contract.status == 'signed' and contract.start_date <= today <= contract.end_date
        chosen = result.get(contract.employee_id)
        chosen_active = chosen and chosen.status == 'signed' and chosen.start_date <= today <= chosen.end_date
        if active or not chosen_active:
            result[contract.employee_id] = contract
    return result


@gpd_access
def contractors(request):
    today = timezone.localdate()
    organizations = user_organizations(request.user)
    active_contract = Contract.objects.filter(
        employee=OuterRef('pk'), status='signed', start_date__lte=today, end_date__gte=today,
    )
    ending_contract = active_contract.filter(end_date__lte=today + timedelta(days=UPCOMING_DAYS))
    live_exams = Q(medical_examinations__is_disabled=False)
    # Медосмотр: общие записи по факторам должности, а без факторов — запись раздела договоров
    people = contractor_queryset(organizations).select_related('organization', 'position', 'gpd_medical').annotate(
        contracts_total=Count('alfa_contracts', distinct=True),
        system_next=Min('medical_examinations__next_date', filter=live_exams),
        system_last=Max('medical_examinations__date_completed', filter=live_exams),
        medical_records=Count('medical_examinations', filter=live_exams, distinct=True),
        has_active=Exists(active_contract), is_ending=Exists(ending_contract),
    ).annotate(
        medical_next=Coalesce('system_next', 'gpd_medical__next_date'),
        medical_last=Coalesce('system_last', 'gpd_medical__date_completed'),
    )
    f = {
        'q': request.GET.get('q', '').strip(),
        'contract': request.GET.get('contract', ''),
        'medical': request.GET.get('medical', ''),
        'position': request.GET.get('position', ''),
    }
    if f['q']:
        people = people.filter(
            Q(full_name_nominative__icontains=f['q']) | Q(phone__icontains=f['q'])
            | Q(personal_id__icontains=f['q'])
        )
    if f['position'].isdigit():
        people = people.filter(position_id=f['position'])
    people = {
        'active': lambda: people.filter(has_active=True),
        'ending': lambda: people.filter(is_ending=True),
        'none': lambda: people.filter(has_active=False),
    }.get(f['contract'], lambda: people)()
    people = {
        'overdue': lambda: people.filter(medical_next__lt=today),
        'soon': lambda: people.filter(medical_next__gte=today, medical_next__lte=today + timedelta(days=MEDICAL_SOON_DAYS)),
        'missing': lambda: people.filter(medical_next__isnull=True),
    }.get(f['medical'], lambda: people)()

    page = Paginator(people, 50).get_page(request.GET.get('page'))
    current = current_contracts(page.object_list, today)
    rows = []
    for person in page.object_list:
        contract = current.get(person.pk)
        rows.append({
            'person': person, 'contract': contract,
            'contract_active': bool(contract and contract.status == 'signed' and contract.start_date <= today <= contract.end_date),
            'medical': medical_state(person.medical_next, today),
            'medical_last': person.medical_last,
            'requisites_missing': missing_requisites(person),
        })
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'alfa_contracts/contractors.html', {
        'rows': rows, 'page': page, 'f': f, 'querystring': params.urlencode(),
        'has_filters': any(f.values()), 'today': today,
        'positions': Position.objects.filter(
            pk__in=contractor_queryset(organizations).values('position'),
        ).order_by('position_name'),
        'show_organization': len(organizations) > 1, 'active_tab': 'contractors',
    })


@gpd_access
@require_POST
def contractor_medical(request, pk):
    """Дата прохождения медосмотра из строки подрядчика.

    Есть вредные факторы у должности — дата пишется в общие медосмотры, как при вводе
    в разделе «Медосмотры»; нет — в медосмотр подрядчика (раз в 24 месяца).
    """
    from deadline_control.models import EmployeeMedicalExamination
    from directory.signals import get_harmful_factors_for_position

    employee = get_object_or_404(contractor_queryset(user_organizations(request.user)), pk=pk)
    exam_date = parse_date(request.POST.get('date'))
    today = timezone.localdate()
    if not exam_date:
        return JsonResponse({'error': 'Укажите дату медосмотра.'}, status=400)
    if exam_date > today:
        return JsonResponse({'error': 'Дата медосмотра не может быть в будущем.'}, status=400)

    with transaction.atomic():
        for factor in get_harmful_factors_for_position(employee.position):
            EmployeeMedicalExamination.objects.get_or_create(employee=employee, harmful_factor=factor)
        exams = list(employee.medical_examinations.filter(is_disabled=False))
        if exams:
            for exam in exams:
                exam.perform_examination(exam_date)
            next_date = min(exam.next_date for exam in exams)
        else:
            next_date = EmployeeMedicalExamination._add_months(exam_date, ContractorMedical.PERIOD_MONTHS)
            ContractorMedical.objects.update_or_create(
                employee=employee, defaults={'date_completed': exam_date, 'next_date': next_date},
            )

    code, label = medical_state(next_date, today)
    return JsonResponse({'code': code, 'label': label, 'date': exam_date.strftime('%d.%m.%Y')})


@gpd_access
def contract_documents(request, pk):
    """Документы по охране труда для подрядчика по договору — как в «Приёмах на работу»."""
    contract = get_object_or_404(
        user_contracts(request).select_related('contract_template', 'employee__position'), pk=pk,
    )
    employee = contract.employee
    if not employee:
        messages.warning(request, 'Подрядчик не выбран из справочника сотрудников — документы по охране труда недоступны.')
        return redirect('gpd:detail', pk=contract.pk)

    if request.method == 'POST':
        allowed = {code for code, _ in ot_documents.ot_choices()}
        codes = [code for code in request.POST.getlist('docs') if code in allowed]
        files, errors = ot_documents.generate(employee, codes, request.user) if codes else ([], [])
        if errors:
            messages.warning(request, 'Не удалось сформировать: ' + ', '.join(errors))
        if not files:
            if not errors:
                messages.error(request, 'Не выбрано ни одного документа.')
            return redirect('gpd:documents', pk=contract.pk)
        if request.POST.get('print'):
            # Печать без скачивания: один PDF, страница открывает его в скрытом окне
            response = HttpResponse(ot_documents.to_pdf(files), content_type='application/pdf')
            response['Content-Disposition'] = 'inline'
            response['X-Frame-Options'] = 'SAMEORIGIN'
            response['Cache-Control'] = 'private, no-store'
            return response
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            used = set()
            for content, filename in files:
                name, n = filename, 2
                while name in used:
                    stem, _, ext = filename.rpartition('.')
                    name, n = f'{stem} ({n}).{ext}', n + 1
                used.add(name)
                archive.writestr(name, content)
        response = HttpResponse(buffer.getvalue(), content_type='application/zip')
        response['Content-Disposition'] = content_disposition_header(
            True, f'Документы ОТ {employee.full_name_nominative}.zip',
        )
        response['Cache-Control'] = 'private, no-store'
        return response

    selected = ot_documents.auto_selected(employee)
    return render(request, 'alfa_contracts/documents.html', {
        'contract': contract, 'employee': employee,
        'ot_items': [(code, name, code in selected) for code, name in ot_documents.ot_choices()],
    })
