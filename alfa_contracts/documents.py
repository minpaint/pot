"""Заполнение образцов Word (docx) договоров и актов."""
from io import BytesIO

from docxtpl import DocxTemplate

# Переменные, доступные в образцах. Показываются на странице настроек.
CUSTOMER_VARIABLES = [
    ('customer_name', 'Полное наименование заказчика'),
    ('customer_address', 'Юридический адрес заказчика'),
    ('customer_unp', 'УНП заказчика'),
    ('customer_bank_account', 'Расчётный счёт заказчика'),
    ('customer_bank', 'Банк и БИК заказчика'),
    ('customer_representative', 'Представитель (в родительном падеже)'),
    ('customer_basis', 'Основание полномочий (в родительном падеже)'),
    ('customer_signer_position', 'Должность подписанта'),
    ('customer_signature_name', 'Подписант: фамилия и инициалы'),
    ('city', 'Место составления документов'),
]
CONTRACT_VARIABLES = [
    ('number', 'Номер договора (б/н, если пусто)'),
    ('signed_date', 'Дата договора'),
    ('start_date', 'Начало работ'),
    ('end_date', 'Окончание работ'),
    ('contractor_name', 'ФИО подрядчика'),
    ('work_name', 'Вид работ (из должности подрядчика)'),
    ('address', 'Адрес регистрации подрядчика'),
    ('personal_id', 'Идентификационный номер подрядчика'),
    ('bank_account', 'Расчётный счёт подрядчика'),
    ('phone', 'Телефон подрядчика'),
    ('gross', 'Стоимость работ'),
    ('tax', 'Подоходный налог'),
    ('social', 'Взнос ФСЗН'),
    ('net', 'К выплате'),
    ('gross_wb', 'Вторая ставка: стоимость'),
    ('tax_wb', 'Вторая ставка: подоходный налог'),
    ('social_wb', 'Вторая ставка: взнос ФСЗН'),
    ('net_wb', 'Вторая ставка: к выплате'),
]
ACT_VARIABLES = [
    ('act_number', 'Номер акта'),
    ('act_date', 'Дата акта'),
    ('contract_number', 'Номер договора'),
    ('contract_date', 'Дата договора'),
    ('contractor_name', 'ФИО подрядчика'),
    ('contractor_signature_name', 'Подпись подрядчика'),
    ('work_name', 'Вид работ по договору'),
    ('period_start', 'Работы с'),
    ('period_end', 'Работы по'),
    ('work_description', 'Выполненные работы'),
    ('work_quantity', 'Объём работ'),
    ('work_amount', 'Стоимость работ'),
    ('total_amount', 'Итого'),
    ('total_amount_words', 'Сумма прописью'),
    ('acceptance_result', 'Результат приёмки'),
    ('remarks', 'Замечания'),
]


def variables_for(kind):
    own = ACT_VARIABLES if kind == 'act' else CONTRACT_VARIABLES
    return CUSTOMER_VARIABLES + own


def unknown_variables(file, kind):
    """Поля образца, которых нет в списке переменных для этого вида документа."""
    known = {name for name, _ in variables_for(kind)}
    return set(DocxTemplate(file).get_undeclared_template_variables()) - known


def as_date(value):
    return value.strftime('%d.%m.%Y') if value else ''


def contract_values(contract, customer):
    values = {name: getattr(contract, name) for name, _ in CONTRACT_VARIABLES}
    values['number'] = contract.number or 'б/н'
    for key in ('signed_date', 'start_date', 'end_date'):
        values[key] = as_date(values[key])
    values.update(customer.as_context())
    return values


def act_values(act, customer):
    contract = act.contract
    values = {
        'act_number': act.number or 'б/н', 'act_date': as_date(act.date),
        'contract_number': contract.number or 'б/н',
        'contract_date': as_date(contract.signed_date),
        'contractor_name': contract.contractor_name,
        'contractor_signature_name': contract.contractor_name,
        'work_name': contract.work_name,
        'period_start': as_date(act.period_start), 'period_end': as_date(act.period_end),
        'work_description': act.description, 'work_quantity': act.quantity,
        'work_amount': act.amount, 'total_amount': act.amount,
        'total_amount_words': act.amount_words, 'acceptance_result': act.result,
        'remarks': act.remarks or 'нет',
    }
    values.update(customer.as_context())
    return values


def render(template, values):
    with template.file.open('rb') as source:
        document = DocxTemplate(BytesIO(source.read()))
    document.render(values, autoescape=True)
    content = BytesIO()
    document.save(content)
    return content.getvalue()
