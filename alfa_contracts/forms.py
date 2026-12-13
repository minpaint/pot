from datetime import timedelta

from django import forms
from django.db.models import Q
from django.core.validators import MinValueValidator
from directory.models import Employee, Position
from directory.utils.permissions import AccessControlHelper
from .models import Act, Contract, ContractTemplate, CustomerProfile
from .rates import amount_in_words, split_net


class DateInput(forms.DateInput):
    """Поле даты браузера: значение только в формате ГГГГ-ММ-ДД, иначе поле показывается пустым."""
    input_type = 'date'

    def __init__(self, attrs=None, format='%Y-%m-%d'):
        super().__init__(attrs, format=format)


def user_organizations(user):
    """Организации, с договорами которых может работать пользователь."""
    return AccessControlHelper.get_accessible_organizations(user).order_by('short_name_ru')


def contractor_queryset(organizations):
    return Employee.objects.visible().filter(
        organization__in=organizations, contract_type='contractor',
    ).order_by('full_name_nominative')


def contract_positions(organizations):
    """Должности, по которым работают подрядчики: с заполненным видом работ по договору подряда."""
    return Position.objects.filter(organization__in=organizations).exclude(contract_work_name='').order_by(
        'position_name',
    )


def rates_for(organization):
    """(подоходный налог %, ФСЗН %) организации; без реквизитов — 13 и 1."""
    profile = CustomerProfile.objects.filter(organization=organization).first() if organization else None
    if profile:
        return profile.tax_rate, profile.social_rate
    return (CustomerProfile._meta.get_field('tax_rate').default,
            CustomerProfile._meta.get_field('social_rate').default)


class OrganizationChoiceMixin:
    """Поле «Организация» из доступных пользователю; при одной — выбрана сразу."""

    def setup_organization(self, user):
        self.organizations = user_organizations(user)
        field = self.fields['organization']
        field.queryset = self.organizations
        field.required = True
        field.label_from_instance = lambda org: org.short_name_ru or org.full_name_ru
        field.widget.attrs['class'] = 'form-select'
        if not self.is_bound and not self.initial.get('organization') and len(self.organizations) == 1:
            self.initial['organization'] = self.organizations[0].pk


class ContractForm(OrganizationChoiceMixin, forms.ModelForm):
    position = forms.ModelChoiceField(
        label='Должность / вид работ', queryset=Position.objects.none(), required=False,
        help_text='С этой должностью подрядчик попадёт в «Сотрудники»: от неё зависят медосмотр, СИЗ и инструктажи.',
    )

    class Meta:
        model = Contract
        exclude = ['template']
        widgets = {
            'work_name': forms.Textarea(attrs={'rows': 2}),
            'signed_date': DateInput(),
            'start_date': DateInput(),
            'end_date': DateInput(),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'
        self.setup_organization(user)
        template_field = self.fields['contract_template']
        template_field.widget.attrs['class'] = 'form-select'
        template_field.required = True
        current = self.instance.contract_template_id
        template_field.queryset = ContractTemplate.objects.filter(
            organization__in=self.organizations, kind=ContractTemplate.KIND_CONTRACT,
        ).filter(Q(is_active=True) | Q(pk=current)).order_by('name')
        template_field.help_text = 'Образцы организации настраиваются в разделе «⚙️ Настройки».'
        self.fields['status'].widget.attrs['class'] = 'form-select'
        self.fields['contractor_name'].required = False
        self.fields['employee'].widget.attrs['class'] = 'form-select'
        self.fields['employee'].queryset = contractor_queryset(self.organizations)
        self.fields['employee'].help_text = 'Выберите подрядчика из справочника или введите ФИО вручную.'
        position_field = self.fields['position']
        position_field.queryset = contract_positions(self.organizations)
        position_field.widget.attrs['class'] = 'form-select'
        if self.instance.employee_id and not self.is_bound:
            self.initial.setdefault('position', self.instance.employee.position_id)
        for name in ('gross', 'tax', 'social', 'net', 'gross_wb', 'tax_wb', 'social_wb', 'net_wb'):
            self.fields[name].validators.append(MinValueValidator(0))
            self.fields[name].widget.attrs['min'] = 0
            self.fields[name].widget.attrs['step'] = '0.01'
        # стоимость, налог и взнос считаются от «к выплате», если их не ввели
        for name in ('gross', 'tax', 'social'):
            self.fields[name].required = False
        self.fields['net'].label = 'К выплате (на руки), BYN'
        self.fields['net_wb'].label = 'Вторая ставка: к выплате, BYN'

    def clean(self):
        data = super().clean()
        employee = data.get('employee')
        organization = data.get('organization')
        self.fill_amounts(data, organization)
        if employee and organization and employee.organization_id != organization.pk:
            self.add_error('employee', 'Подрядчик относится к другой организации.')
        elif employee:
            data['contractor_name'] = employee.full_name_nominative
        elif not data.get('contractor_name'):
            self.add_error('contractor_name', 'Укажите ФИО или выберите подрядчика.')
        position = data.get('position')
        if position and organization and position.organization_id != organization.pk:
            self.add_error('position', 'Должность относится к другой организации.')
        # Вид работ — из должности, если в договоре его не уточнили
        source = employee.position if employee else position
        if not data.get('work_name') and source and source.contract_work_name:
            data['work_name'] = source.contract_work_name
        return data

    REQUISITES = ('personal_id', 'bank_account', 'phone')

    def fill_amounts(self, data, organization):
        """Досчитывает пустые стоимость, налог и взнос от суммы к выплате."""
        tax_rate, social_rate = rates_for(organization)
        for suffix in ('', '_wb'):
            net = data.get('net' + suffix)
            names = ['gross' + suffix, 'tax' + suffix, 'social' + suffix]
            if net is None or all(data.get(name) is not None for name in names):
                continue
            for name, value in zip(names, split_net(net, tax_rate, social_rate)):
                if data.get(name) is None:
                    data[name] = value
                    self.errors.pop(name, None)
        for name in ('gross', 'tax', 'social'):
            if data.get(name) is None and 'net' not in self.errors:
                self.add_error(name, 'Обязательное поле.')

    def positions_data(self):
        """Организация и вид работ каждой должности — для скрипта формы."""
        return {
            str(p.pk): {'organization': p.organization_id, 'work_name': p.contract_work_name}
            for p in self.fields['position'].queryset
        }

    def rates_data(self):
        """Проценты удержаний по организациям — для расчёта в браузере."""
        return {
            str(org.pk): dict(zip(('tax', 'social'), map(str, rates_for(org))))
            for org in self.organizations
        }

    def templates_data(self):
        """Организация и вторая ставка каждого образца — для скрипта формы."""
        return {
            str(t.pk): {
                'organization': t.organization_id, 'second_rate': t.second_rate_label,
                'default_net': '' if t.default_net is None else str(t.default_net),
                'default_net_wb': '' if t.default_net_wb is None else str(t.default_net_wb),
            }
            for t in self.fields['contract_template'].queryset
        }

    def save(self, commit=True):
        contract = super().save(commit=False)
        if commit and not contract.employee_id and contract.organization_id:
            # ФИО вписано вручную — заводим подрядчика в «Сотрудниках», чтобы договор был связан с ним
            contract.employee, _ = find_or_create_contractor(contract.organization, contract.contractor_name, {
                name: getattr(contract, name) for name in ('address', *self.REQUISITES)
            }, position=self.cleaned_data.get('position'), work_name=contract.work_name)
            contract.contractor_name = contract.employee.full_name_nominative
            if not contract.work_name and contract.employee.position:
                contract.work_name = contract.employee.position.contract_work_name
        if commit:
            contract.save()
            self.save_m2m()
            self.update_employee_card(contract)
        return contract

    def update_employee_card(self, contract):
        """Переносит реквизиты из договора в карточку подрядчика.

        Заполняет пустые поля карточки и сохраняет исправления, сделанные в форме;
        пустые значения и нетронутые поля старых договоров карточку не меняют.
        """
        employee = contract.employee
        updates = {}
        for name in self.REQUISITES:
            value = getattr(contract, name)
            if value and (name in self.changed_data or not getattr(employee, name)):
                updates[name] = value
        if contract.address and not employee.place_of_residence:
            updates['place_of_residence'] = contract.address
        if updates:
            # update() не запускает пересчёт медосмотров и прочие сигналы сотрудника
            Employee.objects.filter(pk=employee.pk).update(**updates)

    def autofill_data(self):
        """Данные для подстановки в форму при выборе подрядчика из справочника.

        Реквизиты берутся из карточки сотрудника, а если там пусто — из последнего
        договора с этим подрядчиком. Условия оплаты — всегда из последнего договора.
        """
        employees = self.fields['employee'].queryset.select_related('position')
        latest = {}
        for contract in Contract.objects.filter(employee__in=employees).order_by('signed_date', 'id'):
            latest[contract.employee_id] = contract

        data = {}
        for employee in employees:
            previous = latest.get(employee.pk)
            requisites = {
                name: getattr(employee, name) or getattr(previous, name, '')
                for name in self.REQUISITES
            }
            requisites['contractor_name'] = employee.full_name_nominative
            requisites['address'] = getattr(previous, 'address', '') or employee.place_of_residence
            requisites['work_name'] = (
                employee.position.contract_work_name if employee.position else ''
            ) or getattr(previous, 'work_name', '')
            terms = {}
            if previous:
                for name in ('contract_template', 'gross', 'tax', 'social', 'net',
                             'gross_wb', 'tax_wb', 'social_wb', 'net_wb'):
                    value = getattr(previous, name)
                    terms[name] = '' if value is None else str(value)
            data[str(employee.pk)] = {
                'organization': employee.organization_id, 'requisites': requisites, 'terms': terms,
                'position': employee.position_id,
                'position_name': employee.position.position_name if employee.position else '',
            }
        return data


class ContractorForm(OrganizationChoiceMixin, forms.Form):
    """Заведение подрядчика в справочник сотрудников из формы договора."""
    POSITION_NAME = 'Подрядчик'

    organization = forms.ModelChoiceField(
        queryset=None, error_messages={'required': 'Выберите организацию.'},
    )
    contractor_name = forms.CharField(
        max_length=255, error_messages={'required': 'Укажите ФИО подрядчика.'},
    )
    address = forms.CharField(max_length=400, required=False)
    personal_id = forms.CharField(max_length=80, required=False)
    bank_account = forms.CharField(max_length=80, required=False)
    phone = forms.CharField(max_length=50, required=False)
    position = forms.ModelChoiceField(queryset=Position.objects.none(), required=False)
    work_name = forms.CharField(required=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_organization(user)
        self.fields['position'].queryset = contract_positions(self.organizations)

    def clean(self):
        data = super().clean()
        position, organization = data.get('position'), data.get('organization')
        if position and organization and position.organization_id != organization.pk:
            self.add_error('position', 'Должность относится к другой организации.')
        return data

    def save(self):
        """Возвращает (сотрудник, создан ли). Повторное нажатие не плодит дубли."""
        data = self.cleaned_data
        return find_or_create_contractor(
            data['organization'], data['contractor_name'],
            {name: data[name] for name in ('address', *ContractForm.REQUISITES)},
            position=data.get('position'), work_name=data.get('work_name'),
        )


def pick_position(organization, position=None, work_name=''):
    """Должность нового подрядчика: выбранная; иначе с тем же видом работ; иначе единственная
    должность подрядчиков организации; если их нет — «Подрядчик» (вид работ потом задаётся в должности)."""
    if position:
        return position
    positions = contract_positions([organization])
    if work_name:
        same = positions.filter(contract_work_name__iexact=work_name.strip()).first()
        if same:
            return same
    if positions.count() == 1:
        return positions.get()
    return Position.objects.filter(
        organization=organization, position_name=ContractorForm.POSITION_NAME,
        subdivision=None, department=None,
    ).first() or Position.objects.create(organization=organization, position_name=ContractorForm.POSITION_NAME)


def find_or_create_contractor(organization, name, details, position=None, work_name=''):
    """Подрядчик в справочнике сотрудников: находит по ФИО или заводит нового.

    details — address, personal_id, bank_account, phone; пустые значения карточку не меняют.
    Тёзки с разными идентификационными номерами — разные люди.
    """
    values = {key: details.get(key) for key in ContractForm.REQUISITES if details.get(key)}
    if details.get('address'):
        values['place_of_residence'] = details['address']
    personal_id = details.get('personal_id')
    namesakes = contractor_queryset([organization]).filter(full_name_nominative__iexact=name.strip())
    for employee in namesakes:
        if personal_id and employee.personal_id and employee.personal_id != personal_id:
            continue
        if values:
            Employee.objects.filter(pk=employee.pk).update(**values)
        return employee, False

    position = pick_position(organization, position, work_name)
    employee = Employee.objects.create(
        organization=organization, position=position, contract_type='contractor',
        full_name_nominative=name.strip(), **values,
    )
    return employee, True


class CustomerProfileForm(forms.ModelForm):
    # Короткие подписи в одну строку; примеры — подсказкой внутри поля
    LABELS = {
        'name': '🏢 Полное наименование',
        'unp': '🔢 УНП',
        'address': '📍 Юридический адрес',
        'bank_account': '💳 Расчётный счёт',
        'bank': '🏦 Банк и БИК',
        'representative': '👤 В лице кого?',
        'basis': '📜 На основании чего?',
        'signer_position': '💼 Должность подписанта',
        'signature_name': '🖊️ Подпись (Фамилия И.О.)',
        'city': '📌 Место составления',
        'tax_rate': '🧾 Подоходный налог, %',
        'social_rate': '🛡️ Взнос ФСЗН, %',
    }
    PLACEHOLDERS = {
        'name': 'Общество с ограниченной ответственностью «Ромашка»',
        'address': '220000, г. Минск, ул. Примерная, д. 1',
        'unp': '123456789',
        'bank_account': 'BY00XXXX00000000000000000000',
        'bank': 'ОАО «Банк» XXXXBY2X',
        'representative': 'ведущего специалиста Иванова Ивана Ивановича',
        'basis': 'доверенности №1/2026 от 01.01.2026 или Устава',
        'signer_position': 'Ведущий специалист',
        'signature_name': 'Иванов И.И.',
        'city': 'г. Минск',
    }

    class Meta:
        model = CustomerProfile
        exclude = ['organization']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.widget.attrs['class'] = 'form-control'
            field.widget.attrs['placeholder'] = self.PLACEHOLDERS.get(name, '')
            field.widget.attrs['title'] = field.help_text or field.label
            field.label = self.LABELS.get(name, field.label)
            field.help_text = ''


class ContractTemplateForm(forms.ModelForm):
    """Загрузка образца: проверяет, что файл открывается и в нём нет неизвестных полей."""

    class Meta:
        model = ContractTemplate
        fields = [
            'kind', 'name', 'counterparty', 'file', 'second_rate_label',
            'default_net', 'default_net_wb', 'for_contract', 'is_active',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'
        self.fields['kind'].widget.attrs['class'] = 'form-select'
        self.fields['is_active'].widget.attrs['class'] = 'form-check-input'
        self.fields['file'].widget.attrs['accept'] = '.docx'
        for_contract = self.fields['for_contract']
        for_contract.widget.attrs['class'] = 'form-select'
        for_contract.empty_label = '⭐ Эталонный — для всех договоров без своего акта'
        for_contract.queryset = ContractTemplate.objects.filter(
            organization_id=self.instance.organization_id, kind=ContractTemplate.KIND_CONTRACT,
        ).order_by('name')
        for_contract.label_from_instance = lambda t: f'📄 {t.name}' + ('' if t.is_active else ' (отключён)')
        if self.instance.pk:
            # вид документа не меняется: договоры уже ссылаются на образец
            self.fields['kind'].disabled = True
            self.fields['file'].required = False
            self.fields['file'].help_text = 'Оставьте пустым, чтобы не менять файл.'

    def clean(self):
        data = super().clean()
        upload = self.files.get(self.add_prefix('file'))
        kind = data.get('kind')
        if upload and kind:
            from .documents import unknown_variables
            try:
                unknown = unknown_variables(upload, kind)
            except Exception:
                self.add_error('file', 'Не удалось прочитать файл. Сохраните его в Word в формате .docx.')
            else:
                if unknown:
                    self.add_error('file', 'Неизвестные поля: ' + ', '.join(sorted(unknown))
                                   + '. Проверьте написание по списку переменных.')
            upload.seek(0)
        if kind == ContractTemplate.KIND_ACT:
            data['second_rate_label'] = ''
            data['counterparty'] = ''
            data['default_net'] = None
        else:
            data['for_contract'] = None
        if not data.get('second_rate_label'):
            data['default_net_wb'] = None
        elif not data.get('counterparty'):
            data['counterparty'] = data.get('name', '')
        return data


class ActForm(forms.ModelForm):
    class Meta:
        model = Act
        exclude = ['contract']
        widgets = {
            'date': DateInput(),
            'period_start': DateInput(),
            'period_end': DateInput(),
            'description': forms.Textarea(attrs={'rows': 3}),
            'remarks': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'
        self.fields['amount'].validators.append(MinValueValidator(0))
        self.fields['amount'].widget.attrs['min'] = 0
        self.fields['amount'].widget.attrs['step'] = '0.01'
        words = self.fields['amount_words']
        words.required = False
        words.help_text = 'Заполняется по стоимости; можно поправить.'
        self.fields['quantity'].help_text = 'Например «12 смен» — стоимость посчитается по ставке договора.'

    ACCEPTED = 'работы выполнены в полном объёме и в установленный срок, приняты Заказчиком'

    @classmethod
    def initial_for(cls, contract, today):
        """Новый акт по договору: всё заполнено, сотрудник только проверяет.

        Период — от конца предыдущего акта (или начала договора) до окончания договора,
        но не позже сегодняшнего дня; стоимость — ставка договора за одну смену.
        """
        previous = contract.acts.order_by('-period_end', '-id').first()
        start = previous.period_end + timedelta(days=1) if previous else contract.start_date
        end = max(min(contract.end_date, today), start)
        amount = contract.gross
        return {
            'number': str(contract.acts.count() + 1),
            'date': end, 'period_start': start, 'period_end': end,
            'description': contract.work_name, 'quantity': '1 смена',
            'amount': amount, 'amount_words': amount_in_words(amount) if amount is not None else '',
            'result': cls.ACCEPTED, 'remarks': 'нет',
        }

    def clean(self):
        data = super().clean()
        amount = data.get('amount')
        if amount is not None:
            # прописью — по сумме, если её не правили вручную или сумма изменилась
            previous = self.initial.get('amount')
            stale = previous is not None and data.get('amount_words') == amount_in_words(previous)
            if not data.get('amount_words') or (stale and 'amount' in self.changed_data):
                data['amount_words'] = amount_in_words(amount)
        return data
