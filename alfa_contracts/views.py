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
from django.db.models import Count, Q

from . import documents
from .forms import (
    ActForm, ContractForm, ContractorForm, ContractTemplateForm, CustomerProfileForm, user_organizations,
)
from .models import Act, Contract, ContractTemplate, CustomerProfile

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
        'org': request.GET.get('org', ''),
        'template': request.GET.get('template', ''),
        'status': request.GET.get('status', ''),
        'period_from': parse_date(request.GET.get('period_from')),
        'period_to': parse_date(request.GET.get('period_to')),
        'acts': request.GET.get('acts', ''),
    }
    if f['org'] and organizations.filter(pk=f['org']).exists():
        contracts = contracts.filter(organization_id=f['org'])
    else:
        f['org'] = ''
    # Счётчики считаются по выбранной организации, без остальных фильтров
    totals = {key: filter_by_state(contracts, key, today).count() for key in ('overdue', 'upcoming', 'active', 'draft')}

    if f['q']:
        contracts = contracts.filter(
            Q(contractor_name__icontains=f['q']) | Q(number__icontains=f['q'])
            | Q(personal_id__icontains=f['q']) | Q(phone__icontains=f['q'])
        )
    if f['template'].isdigit():
        contracts = contracts.filter(contract_template_id=f['template'])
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
    has_filters = any(value for key, value in f.items() if key != 'org')
    return render(request, 'alfa_contracts/index.html', {
        'page': page, 'contracts': page.object_list, 'totals': totals, 'f': f,
        'organizations': organizations, 'templates': ContractTemplate.objects.filter(
            organization__in=organizations, kind=ContractTemplate.KIND_CONTRACT,
        ).select_related('organization').order_by('name'),
        'state_filters': STATE_FILTERS, 'querystring': params.urlencode(),
        'org_param': f'org={f["org"]}&' if f['org'] else '', 'has_filters': has_filters,
        'show_organization': len(organizations) > 1,
    })


@gpd_access
def contract_edit(request, pk=None):
    contract = get_object_or_404(user_contracts(request), pk=pk) if pk else None
    # Для нового договора подставляем организацию из общего селектора в шапке
    initial = {}
    selected_org = request.session.get('selected_org_id')
    if not contract and selected_org and user_organizations(request.user).filter(pk=selected_org).exists():
        initial['organization'] = selected_org
    form = ContractForm(request.POST or None, instance=contract, initial=initial, user=request.user)
    if request.method == 'POST' and form.is_valid():
        contract = form.save()
        messages.success(request, 'Договор сохранён.')
        return redirect('gpd:detail', pk=contract.pk)
    return render(request, 'alfa_contracts/contract_form.html', {
        'form': form, 'title': 'Договор подряда', 'contract': contract,
        'autofill': form.autofill_data(), 'templates_data': form.templates_data(),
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
    if not act_template(organization):
        missing.append('образец акта')
    return missing


def act_template(organization):
    return ContractTemplate.objects.filter(
        organization=organization, kind=ContractTemplate.KIND_ACT, is_active=True,
    ).order_by('-updated_at').first()


@gpd_access
def act_create(request, pk, act_pk=None):
    contract = get_object_or_404(user_contracts(request), pk=pk)
    act = get_object_or_404(Act, pk=act_pk, contract=contract) if act_pk else None
    form = ActForm(
        request.POST or None, instance=act,
        initial={'period_start': contract.start_date, 'period_end': contract.end_date, 'date': timezone.localdate()},
    )
    if request.method == 'POST' and form.is_valid():
        act = form.save(commit=False)
        act.contract = contract
        act.save()
        messages.success(request, 'Акт сохранён.')
        return redirect('gpd:detail', pk=pk)
    return render(request, 'alfa_contracts/form.html', {'form': form, 'title': 'Акт выполненных работ', 'contract': contract})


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
    template = act_template(act.contract.organization)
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
        'templates': ContractTemplate.objects.filter(organization=organization).annotate(used=Count('contracts')),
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
