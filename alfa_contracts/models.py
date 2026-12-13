from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.core.exceptions import ValidationError
from django.utils import timezone
from datetime import timedelta


class CustomerProfile(models.Model):
    """Реквизиты организации-заказчика, которые подставляются в договоры и акты."""
    organization = models.OneToOneField(
        'directory.Organization', verbose_name='Организация', on_delete=models.CASCADE,
        related_name='gpd_customer',
    )
    name = models.CharField(
        'Полное наименование', max_length=400,
        help_text='Например: Общество с ограниченной ответственностью «Ромашка»',
    )
    address = models.CharField('Юридический адрес', max_length=400, blank=True)
    unp = models.CharField('УНП', max_length=20, blank=True)
    bank_account = models.CharField('Расчётный счёт', max_length=80, blank=True)
    bank = models.CharField('Банк и БИК', max_length=255, blank=True)
    city = models.CharField('Место составления документов', max_length=100, default='г. Минск')
    representative = models.CharField(
        'Представитель (в родительном падеже)', max_length=255,
        help_text='Например: ведущего специалиста Иванова Ивана Ивановича',
    )
    basis = models.CharField(
        'Основание полномочий (в родительном падеже)', max_length=255,
        help_text='Например: доверенности №1/2026 от 01.01.2026 или Устава',
    )
    signer_position = models.CharField('Должность подписанта', max_length=255, blank=True)
    signature_name = models.CharField(
        'Подписант: фамилия и инициалы', max_length=100, help_text='Например: Иванов И.И.',
    )
    tax_rate = models.DecimalField(
        'Подоходный налог, %', max_digits=5, decimal_places=2, default=13,
        validators=[MinValueValidator(0), MaxValueValidator(50)],
    )
    social_rate = models.DecimalField(
        'Взнос ФСЗН, %', max_digits=5, decimal_places=2, default=1,
        validators=[MinValueValidator(0), MaxValueValidator(50)],
    )

    class Meta:
        verbose_name = 'Реквизиты заказчика'
        verbose_name_plural = 'Реквизиты заказчиков'

    def __str__(self):
        return self.name

    def as_context(self):
        """Переменные customer_* для образцов Word."""
        return {
            'customer_name': self.name, 'customer_address': self.address,
            'customer_unp': self.unp, 'customer_bank_account': self.bank_account,
            'customer_bank': self.bank, 'city': self.city,
            'customer_representative': self.representative, 'customer_basis': self.basis,
            'customer_signer_position': self.signer_position,
            'customer_signature_name': self.signature_name,
        }


class ContractTemplate(models.Model):
    """Образец Word (docx) договора или акта конкретной организации."""
    KIND_CONTRACT = 'contract'
    KIND_ACT = 'act'
    KIND_CHOICES = [(KIND_CONTRACT, 'Договор'), (KIND_ACT, 'Акт выполненных работ')]

    organization = models.ForeignKey(
        'directory.Organization', verbose_name='Организация', on_delete=models.CASCADE,
        related_name='gpd_templates',
    )
    kind = models.CharField('Вид документа', max_length=20, choices=KIND_CHOICES, default=KIND_CONTRACT)
    name = models.CharField('Название', max_length=100, help_text='Например: WB, ОЗОН, Склад Орша')
    counterparty = models.CharField(
        'Контрагент', max_length=100, blank=True,
        help_text='Для кого выполняются работы: WB, ОЗОН и т.п. По нему фильтруется реестр договоров.',
    )
    file = models.FileField(
        'Файл Word', upload_to='gpd_templates/%Y/',
        validators=[FileExtensionValidator(['docx'])],
    )
    second_rate_label = models.CharField(
        'Вторая ставка', max_length=100, blank=True,
        help_text='Название второго вида работ, например «WB комплектация». Пусто — ставка одна.',
    )
    default_net = models.DecimalField(
        'К выплате по умолчанию, BYN', max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)],
        help_text='Подставится в новый договор; стоимость, налог и взнос посчитаются сами.',
    )
    default_net_wb = models.DecimalField(
        'Вторая ставка: к выплате по умолчанию, BYN', max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    for_contract = models.ForeignKey(
        'self', verbose_name='Для договора', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='act_templates', limit_choices_to={'kind': 'contract'},
        help_text='Только для акта. Пусто — эталонный акт: им оформляются договоры без своего акта.',
    )
    is_active = models.BooleanField('Используется', default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['organization', 'kind', 'name']
        verbose_name = 'Образец документа'
        verbose_name_plural = 'Образцы документов'

    def __str__(self):
        return self.name


class ContractorMedical(models.Model):
    """Медосмотр подрядчика, у должности которого нет вредных факторов.

    Если факторы у должности есть, дата пишется в общие медосмотры (EmployeeMedicalExamination).
    """
    PERIOD_MONTHS = 24  # как у всех факторов в справочнике медосмотров

    employee = models.OneToOneField(
        'directory.Employee', verbose_name='Подрядчик', on_delete=models.CASCADE, related_name='gpd_medical',
    )
    date_completed = models.DateField('Дата прохождения')
    next_date = models.DateField('Следующий медосмотр', db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Медосмотр подрядчика'
        verbose_name_plural = 'Медосмотры подрядчиков'

    def __str__(self):
        return f'{self.employee} — {self.date_completed:%d.%m.%Y}'


class Contract(models.Model):
    TEMPLATE_CHOICES = [('wb', 'WB'), ('ozon', 'ОЗОН'), ('orsha', 'Орша')]
    STATUS_CHOICES = [('draft', 'Черновик'), ('signed', 'Заключён'), ('terminated', 'Расторгнут')]

    organization = models.ForeignKey(
        'directory.Organization', verbose_name='Организация (заказчик)', null=True,
        on_delete=models.PROTECT, related_name='work_contracts',
    )
    # Устаревшее поле: образец теперь выбирается из ContractTemplate организации.
    # Колонка остаётся до отдельной миграции удаления.
    template = models.CharField('Образец (устар.)', max_length=10, choices=TEMPLATE_CHOICES, blank=True, default='')
    contract_template = models.ForeignKey(
        ContractTemplate, verbose_name='Образец договора', null=True, on_delete=models.PROTECT,
        related_name='contracts', limit_choices_to={'kind': ContractTemplate.KIND_CONTRACT},
    )
    number = models.CharField('Номер договора', max_length=100, blank=True)
    signed_date = models.DateField('Дата договора')
    start_date = models.DateField('Начало работ')
    end_date = models.DateField('Окончание работ', db_index=True)
    status = models.CharField('Статус', max_length=20, choices=STATUS_CHOICES, default='draft')
    employee = models.ForeignKey(
        'directory.Employee', verbose_name='Подрядчик из справочника', null=True,
        blank=True, on_delete=models.SET_NULL, related_name='alfa_contracts',
    )
    contractor_name = models.CharField('ФИО подрядчика', max_length=255)
    work_name = models.TextField(
        'Вид работ', blank=True,
        help_text='Подставляется из должности подрядчика («Наименование работы по договору подряда»); '
                  'в договоре его можно уточнить.',
    )
    address = models.CharField('Адрес регистрации', max_length=400, blank=True)
    personal_id = models.CharField('Идентификационный номер', max_length=80, blank=True)
    bank_account = models.CharField('Расчётный счёт', max_length=80, blank=True)
    phone = models.CharField('Телефон', max_length=50, blank=True)
    gross = models.DecimalField('Стоимость работ, BYN', max_digits=12, decimal_places=2)
    tax = models.DecimalField('Подоходный налог, BYN', max_digits=12, decimal_places=2)
    social = models.DecimalField('Взнос ФСЗН, BYN', max_digits=12, decimal_places=2)
    net = models.DecimalField('К выплате, BYN', max_digits=12, decimal_places=2)
    gross_wb = models.DecimalField('Вторая ставка: стоимость, BYN', max_digits=12, decimal_places=2, null=True, blank=True)
    tax_wb = models.DecimalField('Вторая ставка: подоходный налог, BYN', max_digits=12, decimal_places=2, null=True, blank=True)
    social_wb = models.DecimalField('Вторая ставка: взнос ФСЗН, BYN', max_digits=12, decimal_places=2, null=True, blank=True)
    net_wb = models.DecimalField('Вторая ставка: к выплате, BYN', max_digits=12, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['end_date', 'contractor_name']
        permissions = [('access_gpd', 'Работа с договорами подряда')]

    def clean(self):
        if self.employee_id and self.organization_id and self.employee.organization_id != self.organization_id:
            raise ValidationError({'employee': 'Подрядчик относится к другой организации.'})
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({'end_date': 'Окончание работ раньше даты начала.'})
        template = self.contract_template
        if template and self.organization_id and template.organization_id != self.organization_id:
            raise ValidationError({'contract_template': 'Образец относится к другой организации.'})
        if template and template.second_rate_label:
            for name in ('gross_wb', 'tax_wb', 'social_wb', 'net_wb'):
                if getattr(self, name) is None:
                    raise ValidationError({name: f'Укажите значение для ставки «{template.second_rate_label}».'})

    @property
    def deadline_code(self):
        """Код состояния для цвета бейджа в реестре."""
        return {
            'Срок работ истёк': 'overdue', 'Заканчивается': 'upcoming', 'Действует': 'active',
        }.get(self.deadline_state, 'muted')

    @property
    def deadline_state(self):
        if self.status != 'signed':
            return self.get_status_display()
        if self.start_date > timezone.localdate():
            return 'Запланирован'
        if self.end_date < timezone.localdate():
            return 'Срок работ истёк'
        if self.end_date <= timezone.localdate() + timedelta(days=14):
            return 'Заканчивается'
        return 'Действует'


class Act(models.Model):
    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name='acts')
    number = models.CharField('Номер акта', max_length=100, blank=True)
    date = models.DateField('Дата акта')
    period_start = models.DateField('Работы с')
    period_end = models.DateField('Работы по')
    description = models.TextField('Выполненные работы')
    quantity = models.CharField('Объём работ', max_length=150, blank=True)
    amount = models.DecimalField('Стоимость, BYN', max_digits=12, decimal_places=2)
    amount_words = models.CharField('Сумма прописью', max_length=255)
    result = models.CharField('Результат приёмки', max_length=255)
    remarks = models.TextField('Замечания', blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def clean(self):
        if self.period_start and self.period_end and self.period_end < self.period_start:
            raise ValidationError({'period_end': 'Дата окончания раньше даты начала.'})
