from datetime import date, timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
import shutil
import tempfile

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from . import documents
from django.utils import timezone
from docx import Document
from directory.models import Employee, Organization, Position

from .models import Contract, ContractTemplate, CustomerProfile
from .rates import split_net

MEDIA = tempfile.mkdtemp(prefix='gpd-test-media-')


def make_docx(*lines):
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    content = BytesIO()
    document.save(content)
    return content.getvalue()


CONTRACT_DOCX = make_docx(
    'Заказчик {{ customer_name }}, в лице {{ customer_representative }}, УНП {{ customer_unp }}',
    'Договор {{ number }} от {{ signed_date }}: {{ start_date }} — {{ end_date }}',
    'Подрядчик {{ contractor_name }}, {{ gross }} / {{ gross_wb }}',
)
ACT_DOCX = make_docx('Акт {{ act_number }}: {{ customer_name }} и {{ contractor_name }}, {{ work_description }}')


def make_org(name):
    return Organization.objects.create(
        full_name_ru=name, short_name_ru=name, full_name_by=name, short_name_by=name,
    )


@override_settings(MEDIA_ROOT=MEDIA)
class GpdContractsTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def add_template(self, org, name, kind='contract', second='', data=CONTRACT_DOCX):
        template = ContractTemplate(
            organization=org, kind=kind, name=name, second_rate_label=second,
            counterparty=name if kind == 'contract' else '',
        )
        template.file.save(f'{name}.docx', ContentFile(data), save=True)
        return template

    def setUp(self):
        users = get_user_model()
        self.org = make_org('Альфа')
        CustomerProfile.objects.create(
            organization=self.org, name='ООО «Заказчик-Тест»', unp='123',
            representative='директора Петрова П.П.', basis='Устава', signature_name='Петров П.П.',
        )
        self.wb = self.add_template(self.org, 'WB', second='WB комплектация')
        self.ozon = self.add_template(self.org, 'ОЗОН')
        self.act_template = self.add_template(self.org, 'Акт', kind='act', data=ACT_DOCX)
        self.access = Permission.objects.get(codename='access_gpd')
        self.alfa = users.objects.create_user(username='alfa', password='password')
        self.alfa.user_permissions.add(self.access)
        self.alfa.profile.organizations.add(self.org)
        self.other = users.objects.create_user(username='other', password='password')
        self.other.profile.organizations.add(self.org)
        self.admin = users.objects.create_superuser(username='admin', password='password', email='a@example.com')
        self.contract = Contract.objects.create(
            organization=self.org, contract_template=self.wb, contractor_name='Иванов Тестовый', signed_date=date(2026, 1, 1),
            start_date=date(2026, 1, 2), end_date=timezone.localdate() - timedelta(days=1),
            status='signed', gross=115.12, tax=14.97, social=1.15, net=99,
            gross_wb=153.49, tax_wb=19.96, social_wb=1.53, net_wb=132,
        )

    def test_permissions_for_list_details_and_documents(self):
        self.client.force_login(self.other)
        for url in [
            reverse('gpd:index'),
            reverse('gpd:detail', args=[self.contract.pk]),
            reverse('gpd:document', args=[self.contract.pk]),
            reverse('gpd:act_create', args=[self.contract.pk]),
        ]:
            self.assertEqual(self.client.get(url).status_code, 403)
        for user in (self.alfa, self.admin):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('gpd:index')).status_code, 200)
            self.assertEqual(self.client.get(reverse('gpd:detail', args=[self.contract.pk])).status_code, 200)

    def test_contracts_are_isolated_by_organization(self):
        beta = make_org('Бета')
        beta_user = get_user_model().objects.create_user(username='beta', password='password')
        beta_user.user_permissions.add(self.access)
        beta_user.profile.organizations.add(beta)
        self.client.force_login(beta_user)
        self.assertNotContains(self.client.get(reverse('gpd:index')), 'Иванов Тестовый')
        for name in ('detail', 'edit', 'document', 'act_create'):
            self.assertEqual(self.client.get(reverse(f'gpd:{name}', args=[self.contract.pk])).status_code, 404)
        response = self.client.post(reverse('gpd:contractor_save'), {
            'organization': self.org.pk, 'contractor_name': 'Чужой',
        })
        self.assertEqual(response.status_code, 400)

    def test_old_alfa_links_redirect_to_gpd(self):
        response = self.client.get(f'/alfa/{self.contract.pk}/?x=1')
        self.assertRedirects(response, f'/gpd/{self.contract.pk}/?x=1', fetch_redirect_response=False)

    def test_index_filters(self):
        Contract.objects.create(
            organization=self.org, contract_template=self.ozon, number='ОЗ-1', contractor_name='Петров Активный',
            signed_date=date(2026, 1, 1), start_date=timezone.localdate() - timedelta(days=5),
            end_date=timezone.localdate() + timedelta(days=60), status='signed',
            gross=1, tax=0, social=0, net=1,
        )
        self.client.force_login(self.alfa)
        url = reverse('gpd:index')

        def names(params):
            return [c.contractor_name for c in self.client.get(url, params).context['contracts']]

        self.assertEqual(names({'status': 'active'}), ['Петров Активный'])
        self.assertEqual(names({'counterparty': 'WB'}), ['Иванов Тестовый'])
        # у контрагента может быть несколько образцов — фильтр объединяет их
        wb2 = self.add_template(self.org, 'WB-2', second='WB комплектация')
        ContractTemplate.objects.filter(pk=wb2.pk).update(counterparty='WB')
        Contract.objects.filter(number='ОЗ-1').update(contract_template=wb2)
        self.assertEqual(len(names({'counterparty': 'WB'})), 2)
        response = self.client.get(url)
        self.assertEqual(list(response.context['counterparties']), ['WB', 'ОЗОН'])
        self.assertNotContains(response, 'name="org"')
        Contract.objects.filter(number='ОЗ-1').update(contract_template=self.ozon)
        self.assertEqual(names({'q': 'ОЗ-1'}), ['Петров Активный'])
        self.assertEqual(names({'acts': 'with'}), [])
        self.assertEqual(len(names({'acts': 'without'})), 2)
        future = (timezone.localdate() + timedelta(days=30)).isoformat()
        self.assertEqual(names({'period_from': future}), ['Петров Активный'])
        self.assertEqual(names({'period_to': '2025-01-01'}), [])
        self.assertEqual(len(names({'period_from': 'мусор'})), 2)

    def test_overdue_filter_and_word_rates(self):
        self.client.force_login(self.alfa)
        response = self.client.get(reverse('gpd:index'), {'status': 'overdue'})
        self.assertContains(response, self.contract.contractor_name)
        response = self.client.get(reverse('gpd:document', args=[self.contract.pk]))
        self.assertEqual(response.status_code, 200)
        document = Document(BytesIO(response.content))
        text = '\n'.join(p.text for p in document.paragraphs)
        self.assertIn('Иванов Тестовый', text)
        self.assertIn('ООО «Заказчик-Тест», в лице директора Петрова П.П., УНП 123', text)
        self.assertIn('115.12', text)
        self.assertIn('153.49', text)
        self.assertNotIn('{{', text)

    def test_create_contract_and_generate_all_templates(self):
        self.client.force_login(self.alfa)
        payload = {
            'organization': self.org.pk, 'contract_template': self.wb.pk, 'number': 'П-1', 'signed_date': '2026-01-01',
            'start_date': '2026-01-02', 'end_date': '2026-12-31',
            'status': 'draft', 'contractor_name': 'Тестовый Подрядчик',
            'gross': '115.12', 'tax': '14.97', 'social': '1.15', 'net': '99.00',
            'gross_wb': '153.49', 'tax_wb': '19.96', 'social_wb': '1.53', 'net_wb': '132.00',
        }
        response = self.client.post(reverse('gpd:create'), payload)
        self.assertEqual(response.status_code, 302)
        created = Contract.objects.get(number='П-1')
        self.assertEqual(created.contractor_name, 'Тестовый Подрядчик')
        for variant in (self.wb, self.ozon):
            created.contract_template = variant
            created.save()
            response = self.client.get(reverse('gpd:document', args=[created.pk]))
            self.assertEqual(response.status_code, 200)
            text = '\n'.join(p.text for p in Document(BytesIO(response.content)).paragraphs)
            self.assertIn('Тестовый Подрядчик', text)
            self.assertIn('02.01.2026', text)
            self.assertIn('31.12.2026', text)

    def test_invalid_second_rate_and_dates_are_rejected(self):
        self.client.force_login(self.alfa)
        response = self.client.post(reverse('gpd:create'), {
            'organization': self.org.pk, 'contract_template': self.wb.pk, 'signed_date': '2026-01-01', 'start_date': '2026-02-01',
            'end_date': '2026-01-01', 'status': 'draft', 'contractor_name': 'Имя',
            'gross': '10', 'tax': '1', 'social': '1', 'net': '8',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'end_date', 'Окончание работ раньше даты начала.')
        self.assertEqual(Contract.objects.count(), 1)

    def test_select_contractor_is_limited_to_user_organizations(self):
        alfa_org = self.org
        other_org = make_org('Другая организация')
        position = Position.objects.create(organization=alfa_org, position_name='Подрядчик')
        other_position = Position.objects.create(organization=other_org, position_name='Подрядчик')
        allowed = Employee.objects.create(
            organization=alfa_org, position=position, full_name_nominative='Разрешённый Подрядчик',
            contract_type='contractor',
        )
        forbidden = Employee.objects.create(
            organization=other_org, position=other_position, full_name_nominative='Чужой Подрядчик',
            contract_type='contractor',
        )
        self.client.force_login(self.alfa)
        payload = {
            'organization': alfa_org.pk, 'contract_template': self.ozon.pk, 'number': 'П-2', 'signed_date': '2026-01-01',
            'start_date': '2026-01-02', 'end_date': '2026-12-31', 'status': 'draft',
            'gross': '10', 'tax': '1', 'social': '1', 'net': '8',
        }
        response = self.client.post(reverse('gpd:create'), {**payload, 'employee': forbidden.pk})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        response = self.client.post(reverse('gpd:create'), {**payload, 'employee': allowed.pk})
        self.assertEqual(response.status_code, 302)
        contract = Contract.objects.get(number='П-2')
        self.assertEqual(contract.contractor_name, allowed.full_name_nominative)

        contract.phone = '+375 29 111-11-11'
        contract.save()
        response = self.client.get(reverse('gpd:create'))
        autofill = response.context['autofill']
        self.assertEqual(list(autofill), [str(allowed.pk)])
        self.assertEqual(autofill[str(allowed.pk)]['requisites']['phone'], '+375 29 111-11-11')
        self.assertEqual(autofill[str(allowed.pk)]['terms']['gross'], '10.00')

        # реквизиты из договора попадают в пустую карточку, карточка важнее старых договоров
        response = self.client.post(reverse('gpd:create'), {
            **payload, 'number': 'П-3', 'employee': allowed.pk,
            'personal_id': 'ИН-1', 'phone': '222', 'address': 'г. Минск',
        })
        self.assertEqual(response.status_code, 302)
        allowed.refresh_from_db()
        self.assertEqual(
            (allowed.personal_id, allowed.phone, allowed.place_of_residence),
            ('ИН-1', '222', 'г. Минск'),
        )
        Employee.objects.filter(pk=allowed.pk).update(bank_account='BY-КАРТОЧКА')
        autofill = self.client.get(reverse('gpd:create')).context['autofill']
        self.assertEqual(autofill[str(allowed.pk)]['requisites']['bank_account'], 'BY-КАРТОЧКА')

    def test_save_contractor_to_directory(self):
        org = self.org
        url = reverse('gpd:contractor_save')

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, {'contractor_name': 'Имя'}).status_code, 403)
        self.client.force_login(self.alfa)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {'contractor_name': ' '}).status_code, 400)

        payload = {'organization': org.pk, 'contractor_name': 'Новый Подрядчик', 'personal_id': 'ИН-7', 'address': 'г. Минск'}
        first = self.client.post(url, payload).json()
        second = self.client.post(url, {**payload, 'phone': '333'}).json()
        self.assertTrue(first['created'])
        self.assertFalse(second['created'])
        self.assertEqual(first['id'], second['id'])
        employee = Employee.objects.get(pk=first['id'])
        self.assertEqual(
            (employee.contract_type, employee.position.position_name, employee.phone, employee.place_of_residence),
            ('contractor', 'Подрядчик', '333', 'г. Минск'),
        )
        namesake = self.client.post(url, {**payload, 'personal_id': 'ИН-8'}).json()
        self.assertTrue(namesake['created'])
        self.assertEqual(Position.objects.filter(organization=org).count(), 1)

    def test_act_creation_and_download(self):
        self.client.force_login(self.alfa)
        response = self.client.post(reverse('gpd:act_create', args=[self.contract.pk]), {
            'number': '1', 'date': '2026-01-15', 'period_start': '2026-01-02',
            'period_end': '2026-01-15', 'description': 'Сортировка',
            'quantity': '1', 'amount': '50.00', 'amount_words': 'пятьдесят рублей',
            'result': 'работы приняты', 'remarks': '',
        })
        self.assertEqual(response.status_code, 302)
        act = self.contract.acts.get()
        response = self.client.get(reverse('gpd:act_document', args=[act.pk]))
        self.assertEqual(response.status_code, 200)
        document = Document(BytesIO(response.content))
        content = '\n'.join(
            [p.text for p in document.paragraphs]
            + [cell.text for table in document.tables for row in table.rows for cell in row.cells]
        )
        self.assertIn('Иванов Тестовый', content)
        self.assertIn('Сортировка', content)
        self.assertIn('ООО «Заказчик-Тест»', content)
        self.assertNotIn('{{', content)
        response = self.client.post(reverse('gpd:act_edit', args=[self.contract.pk, act.pk]), {
            'number': '2', 'date': '2026-01-15', 'period_start': '2026-01-02',
            'period_end': '2026-01-15', 'description': 'Комплектация',
            'quantity': '1', 'amount': '60.00', 'amount_words': 'шестьдесят рублей',
            'result': 'работы приняты', 'remarks': '',
        })
        self.assertEqual(response.status_code, 302)
        act.refresh_from_db()
        self.assertEqual(act.number, '2')
        self.assertEqual(self.contract.acts.count(), 1)

    def test_second_rate_required_only_for_its_template(self):
        self.client.force_login(self.alfa)
        payload = {
            'organization': self.org.pk, 'signed_date': '2026-01-01', 'start_date': '2026-01-02',
            'end_date': '2026-01-31', 'status': 'draft', 'contractor_name': 'Имя',
            'gross': '10', 'tax': '1', 'social': '1', 'net': '8',
        }
        response = self.client.post(reverse('gpd:create'), {**payload, 'contract_template': self.wb.pk})
        self.assertEqual(response.status_code, 200)
        self.assertIn('gross_wb', response.context['form'].errors)
        response = self.client.post(reverse('gpd:create'), {**payload, 'contract_template': self.ozon.pk})
        self.assertEqual(response.status_code, 302)

    def test_templates_and_customer_are_per_organization(self):
        beta = make_org('Бета')
        beta_template = self.add_template(beta, 'Бета-склад')
        self.client.force_login(self.alfa)
        # чужой образец не выбрать
        response = self.client.post(reverse('gpd:create'), {
            'organization': self.org.pk, 'contract_template': beta_template.pk,
            'signed_date': '2026-01-01', 'start_date': '2026-01-02', 'end_date': '2026-01-31',
            'status': 'draft', 'contractor_name': 'Имя', 'gross': '1', 'tax': '0', 'social': '0', 'net': '1',
        })
        self.assertIn('contract_template', response.context['form'].errors)
        # ни скачать, ни изменить чужой образец нельзя
        self.assertEqual(self.client.get(reverse('gpd:template_file', args=[beta_template.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('gpd:template_edit', args=[beta_template.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('gpd:template_file', args=[self.wb.pk])).status_code, 200)
        # без реквизитов заказчика документ не собирается, а пользователь видит подсказку
        CustomerProfile.objects.all().delete()
        response = self.client.get(reverse('gpd:document', args=[self.contract.pk]))
        self.assertRedirects(response, reverse('gpd:detail', args=[self.contract.pk]), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse('gpd:detail', args=[self.contract.pk])), 'реквизиты заказчика')

    def test_settings_save_profile_and_upload_template(self):
        self.client.force_login(self.alfa)
        url = reverse('gpd:settings')
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {
            'org': self.org.pk, 'name': 'ООО «Новое имя»', 'city': 'г. Гомель',
            'representative': 'директора', 'basis': 'Устава', 'signature_name': 'Иванов И.И.',
            'tax_rate': '13', 'social_rate': '1',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.org.gpd_customer.__class__.objects.get(organization=self.org).name, 'ООО «Новое имя»')

        create = reverse('gpd:template_create') + f'?org={self.org.pk}'
        bad = SimpleUploadedFile('bad.docx', make_docx('{{ customr_name }}'))
        response = self.client.post(create, {'kind': 'contract', 'name': 'Новый', 'file': bad, 'is_active': 'on'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('customr_name', str(response.context['form'].errors))
        junk = SimpleUploadedFile('junk.docx', b'not a docx')
        response = self.client.post(create, {'kind': 'contract', 'name': 'Новый', 'file': junk, 'is_active': 'on'})
        self.assertIn('file', response.context['form'].errors)
        good = SimpleUploadedFile('good.docx', CONTRACT_DOCX)
        response = self.client.post(create, {'kind': 'contract', 'name': 'Новый', 'file': good, 'is_active': 'on'})
        self.assertEqual(response.status_code, 302)
        created = ContractTemplate.objects.get(name='Новый')
        self.assertEqual(created.organization, self.org)
        # изменение без нового файла сохраняет старый, вид документа не меняется
        response = self.client.post(reverse('gpd:template_edit', args=[created.pk]), {
            'kind': 'act', 'name': 'Новый-2', 'second_rate_label': '',
        })
        self.assertEqual(response.status_code, 302)
        created.refresh_from_db()
        self.assertEqual((created.name, created.kind, created.is_active), ('Новый-2', 'contract', False))
        self.assertTrue(created.file)

    def test_split_net_matches_manual_contracts(self):
        from decimal import Decimal as D
        self.assertEqual(split_net('99.00', 13, 1), (D('115.12'), D('14.97'), D('1.15')))
        self.assertEqual(split_net('132.00', 13, 1), (D('153.49'), D('19.96'), D('1.53')))
        for net in ('1', '57.35', '250', '1000.01'):
            gross, tax, social = split_net(net, 13, 1)
            self.assertEqual(gross - tax - social, D(net))

    def test_amounts_calculated_from_net_and_template_defaults(self):
        CustomerProfile.objects.filter(organization=self.org).update(tax_rate=20, social_rate=1)
        ContractTemplate.objects.filter(pk=self.wb.pk).update(default_net='99.00', default_net_wb='132.00')
        self.client.force_login(self.alfa)
        response = self.client.get(reverse('gpd:create'))
        self.assertEqual(response.context['templates_data'][str(self.wb.pk)]['default_net'], '99.00')
        self.assertEqual(response.context['rates_data'][str(self.org.pk)], {'tax': '20.00', 'social': '1.00'})
        # введена только сумма к выплате — остальное досчитывается на сервере по процентам организации
        response = self.client.post(reverse('gpd:create'), {
            'organization': self.org.pk, 'contract_template': self.wb.pk, 'number': 'Р-1',
            'signed_date': '2026-01-01', 'start_date': '2026-01-02', 'end_date': '2026-01-31',
            'status': 'draft', 'contractor_name': 'Имя', 'net': '79.00', 'net_wb': '158.00',
        })
        self.assertEqual(response.status_code, 302)
        c = Contract.objects.get(number='Р-1')
        self.assertEqual((str(c.gross), str(c.tax), str(c.social), str(c.net)), ('100.00', '20.00', '1.00', '79.00'))
        self.assertEqual((str(c.gross_wb), str(c.tax_wb), str(c.social_wb)), ('200.00', '40.00', '2.00'))
        # введённые вручную суммы не пересчитываются
        response = self.client.post(reverse('gpd:edit', args=[c.pk]), {
            'organization': self.org.pk, 'contract_template': self.ozon.pk, 'number': 'Р-1',
            'signed_date': '2026-01-01', 'start_date': '2026-01-02', 'end_date': '2026-01-31',
            'status': 'draft', 'contractor_name': 'Имя', 'net': '79.00',
            'gross': '101.00', 'tax': '21.00', 'social': '1.00',
        })
        self.assertEqual(response.status_code, 302)
        c.refresh_from_db()
        self.assertEqual(str(c.gross), '101.00')
        # без суммы к выплате — ошибка на поле
        response = self.client.post(reverse('gpd:create'), {
            'organization': self.org.pk, 'contract_template': self.ozon.pk,
            'signed_date': '2026-01-01', 'start_date': '2026-01-02', 'end_date': '2026-01-31',
            'status': 'draft', 'contractor_name': 'Имя',
        })
        self.assertIn('net', response.context['form'].errors)

    def test_manual_contractor_name_is_linked_to_employee(self):
        self.client.force_login(self.alfa)
        response = self.client.post(reverse('gpd:create'), {
            'organization': self.org.pk, 'contract_template': self.ozon.pk, 'number': 'Р-9',
            'signed_date': '2026-01-01', 'start_date': '2026-01-02', 'end_date': '2026-01-31',
            'status': 'draft', 'contractor_name': 'Ручной Подрядчик', 'phone': '555', 'net': '10',
        })
        self.assertEqual(response.status_code, 302)
        contract = Contract.objects.get(number='Р-9')
        self.assertIsNotNone(contract.employee)
        self.assertEqual(
            (contract.employee.full_name_nominative, contract.employee.contract_type, contract.employee.phone),
            ('Ручной Подрядчик', 'contractor', '555'),
        )

    def make_contractor(self, name='Сидоров Подрядчик'):
        position = Position.objects.get_or_create(organization=self.org, position_name='Подрядчик')[0]
        return Employee.objects.create(
            organization=self.org, position=position, full_name_nominative=name, contract_type='contractor',
        )

    def test_contractors_tab_filters_and_profile_block(self):
        person = self.make_contractor()
        idle = self.make_contractor('Без Договора')
        Contract.objects.filter(pk=self.contract.pk).update(
            employee=person, start_date=timezone.localdate() - timedelta(days=1),
            end_date=timezone.localdate() + timedelta(days=5),
        )
        self.client.force_login(self.alfa)
        url = reverse('gpd:contractors')

        def names(params):
            return [row['person'].full_name_nominative for row in self.client.get(url, params).context['rows']]

        self.assertEqual(sorted(names({})), ['Без Договора', 'Сидоров Подрядчик'])
        self.assertEqual(names({'contract': 'active'}), ['Сидоров Подрядчик'])
        self.assertEqual(names({'contract': 'ending'}), ['Сидоров Подрядчик'])
        self.assertEqual(names({'contract': 'none'}), ['Без Договора'])
        self.assertEqual(sorted(names({'medical': 'missing'})), ['Без Договора', 'Сидоров Подрядчик'])
        response = self.client.get(url)
        self.assertContains(response, reverse('gpd:documents', args=[self.contract.pk]))
        self.assertContains(response, f"{reverse('gpd:create')}?employee={idle.pk}")
        # новый договор с выбранным подрядчиком
        form = self.client.get(reverse('gpd:create'), {'employee': person.pk}).context['form']
        self.assertEqual(form.initial['employee'], person.pk)
        # в профиле сотрудника — блок договоров подряда
        profile = self.client.get(reverse('directory:employees:employee_profile', args=[person.pk]))
        self.assertContains(profile, '📋 Договоры подряда')
        self.assertContains(profile, reverse('gpd:detail', args=[self.contract.pk]))

    def test_medical_date_from_contractor_row(self):
        from deadline_control.models import HarmfulFactor, PositionMedicalFactor
        from .models import ContractorMedical
        person = self.make_contractor()
        self.client.force_login(self.alfa)
        url = reverse('gpd:contractor_medical', args=[person.pk])
        self.assertEqual(self.client.post(url, {'date': ''}).status_code, 400)
        future = (timezone.localdate() + timedelta(days=1)).isoformat()
        self.assertEqual(self.client.post(url, {'date': future}).status_code, 400)
        # у должности нет факторов — фактор не спрашиваем, медосмотр подрядчика раз в 24 месяца
        response = self.client.post(url, {'date': '2026-06-01'})
        self.assertEqual(response.status_code, 200)
        medical = ContractorMedical.objects.get(employee=person)
        self.assertEqual((str(medical.date_completed), str(medical.next_date)), ('2026-06-01', '2028-06-01'))
        self.assertEqual(self.client.post(url, {'date': '2026-07-01'}).status_code, 200)
        self.assertEqual(ContractorMedical.objects.filter(employee=person).count(), 1)
        rows = self.client.get(reverse('gpd:contractors')).context['rows']
        row = next(r for r in rows if r['person'].pk == person.pk)
        self.assertEqual(str(row['medical_last']), '2026-07-01')
        self.assertEqual(row['medical'][0], 'active')

        # фактор у должности есть — дата уходит в общие медосмотры
        factor = HarmfulFactor.objects.create(short_name='Тестовый фактор', full_name='Тестовый фактор', periodicity=12)
        PositionMedicalFactor.objects.create(position=person.position, harmful_factor=factor)
        self.assertEqual(self.client.post(url, {'date': '2026-08-01'}).status_code, 200)
        exam = person.medical_examinations.get()
        self.assertEqual((str(exam.date_completed), str(exam.next_date)), ('2026-08-01', '2027-08-01'))

        # чужого подрядчика не тронуть
        other = make_org('Чужая')
        stranger = Employee.objects.create(
            organization=other, position=Position.objects.create(organization=other, position_name='П'),
            full_name_nominative='Чужой', contract_type='contractor',
        )
        self.assertEqual(self.client.post(reverse('gpd:contractor_medical', args=[stranger.pk]), {'date': '2026-06-01'}).status_code, 404)

    def test_requisites_hint_lists_missing(self):
        person = self.make_contractor()
        Employee.objects.filter(pk=person.pk).update(personal_id='ИН', phone='1')
        self.client.force_login(self.alfa)
        response = self.client.get(reverse('gpd:contractors'))
        self.assertContains(response, 'Не хватает: расчётный счёт, адрес.')
        Employee.objects.filter(pk=person.pk).update(bank_account='BY', place_of_residence='г. Минск')
        self.assertContains(self.client.get(reverse('gpd:contractors')), 'Все реквизиты для договора заполнены')

    def test_contract_documents_only_ot(self):
        from unittest import mock
        self.client.force_login(self.alfa)
        url = reverse('gpd:documents', args=[self.contract.pk])
        # подрядчик не из справочника — документов ОТ нет, возврат к договору
        self.assertRedirects(self.client.get(url), reverse('gpd:detail', args=[self.contract.pk]))
        self.contract.employee = self.make_contractor()
        self.contract.save()
        choices = [('personal_ot_card', 'Личная карточка'), ('siz_card', 'Карточка СИЗ')]
        with mock.patch('alfa_contracts.ot_documents.ot_choices', return_value=choices), \
                mock.patch('alfa_contracts.ot_documents.auto_selected', return_value={'personal_ot_card'}), \
                mock.patch('alfa_contracts.ot_documents.generate', return_value=([(b'x', 'Карточка.docx')], [])) as generate:
            response = self.client.get(url)
            self.assertContains(response, 'Личная карточка')
            self.assertNotContains(response, 'Договор подряда ·')
            self.assertEqual(response.context['ot_items'][0], ('personal_ot_card', 'Личная карточка', True))
            response = self.client.post(url, {'docs': ['personal_ot_card', 'contract']})
            self.assertEqual(response['Content-Type'], 'application/zip')
            self.assertEqual(generate.call_args.args[1], ['personal_ot_card'])
            self.assertEqual(self.client.post(url, {}).status_code, 302)
            with mock.patch('alfa_contracts.ot_documents.to_pdf', return_value=b'%PDF') as to_pdf:
                response = self.client.post(url, {'docs': ['personal_ot_card'], 'print': '1'})
            self.assertEqual((response['Content-Type'], response['Content-Disposition']), ('application/pdf', 'inline'))
            to_pdf.assert_called_once()
        # распоряжений о стажировке у подрядчика нет
        from . import ot_documents
        self.assertNotIn('all_orders', ot_documents.GENERATED)
        # в реестре у договора — Word, документы ОТ и «➕ акт»
        index = self.client.get(reverse('gpd:index'))
        self.assertContains(index, reverse('gpd:act_create', args=[self.contract.pk]))
        self.assertContains(index, reverse('gpd:document', args=[self.contract.pk]))
        self.assertContains(index, '🦺 Документы ОТ')

    def test_work_name_flows_from_position_to_contract_and_word(self):
        position = Position.objects.create(
            organization=self.org, position_name='Комплектовщик товаров',
            contract_work_name='комплектация, сортировка товаров',
        )
        person = Employee.objects.create(
            organization=self.org, position=position, full_name_nominative='Комплектовщик Иван',
            contract_type='contractor',
        )
        self.client.force_login(self.alfa)
        page = self.client.get(reverse('gpd:create'))
        form = page.context['form']
        self.assertEqual(form.autofill_data()[str(person.pk)]['requisites']['work_name'], 'комплектация, сортировка товаров')
        self.assertEqual(form.positions_data()[str(position.pk)]['work_name'], 'комплектация, сортировка товаров')
        base = {
            'organization': self.org.pk, 'contract_template': self.ozon.pk, 'signed_date': '2026-01-01',
            'start_date': '2026-01-02', 'end_date': '2026-01-31', 'status': 'draft', 'net': '10',
        }
        # подрядчик из справочника — вид работ из его должности
        self.client.post(reverse('gpd:create'), {**base, 'number': 'В-1', 'employee': person.pk})
        self.assertEqual(Contract.objects.get(number='В-1').work_name, 'комплектация, сортировка товаров')
        # уточнённый вручную вид работ не затирается
        self.client.post(reverse('gpd:create'), {**base, 'number': 'В-2', 'employee': person.pk, 'work_name': 'упаковка'})
        self.assertEqual(Contract.objects.get(number='В-2').work_name, 'упаковка')
        # новый подрядчик вручную — заводится с должностью подрядчиков организации, а не «Подрядчик»
        self.client.post(reverse('gpd:create'), {**base, 'number': 'В-3', 'contractor_name': 'Новый Комплектовщик'})
        contract = Contract.objects.get(number='В-3')
        self.assertEqual(contract.employee.position, position)
        self.assertEqual(contract.work_name, 'комплектация, сортировка товаров')
        # поле в Word и вид работ по умолчанию в акте
        self.assertIn('work_name', {name for name, _ in documents.CONTRACT_VARIABLES})
        values = documents.contract_values(contract, self.org.gpd_customer)
        self.assertEqual(values['work_name'], 'комплектация, сортировка товаров')
        act_form = self.client.get(reverse('gpd:act_create', args=[contract.pk])).context['form']
        self.assertEqual(act_form.initial['description'], 'комплектация, сортировка товаров')
        # вкладка «Подрядчики» показывает должность и вид работ
        self.assertContains(
            self.client.get(reverse('gpd:contractors')),
            'data-tip="🔨 Вид работ по договору подряда: комплектация, сортировка товаров"',
        )

    def test_save_contractor_with_chosen_position(self):
        loader = Position.objects.create(organization=self.org, position_name='Грузчик', contract_work_name='погрузка')
        Position.objects.create(organization=self.org, position_name='Комплектовщик', contract_work_name='комплектация')
        self.client.force_login(self.alfa)
        response = self.client.post(reverse('gpd:contractor_save'), {
            'organization': self.org.pk, 'contractor_name': 'Петров Грузчик', 'position': loader.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Employee.objects.get(pk=response.json()['id']).position, loader)
        self.assertEqual(response.json()['autofill']['requisites']['work_name'], 'погрузка')

    def test_new_act_is_prefilled_from_contract(self):
        from .rates import amount_in_words
        Contract.objects.filter(pk=self.contract.pk).update(work_name='комплектация товаров')
        self.contract.refresh_from_db()
        self.client.force_login(self.alfa)
        url = reverse('gpd:act_create', args=[self.contract.pk])
        initial = self.client.get(url).context['form'].initial
        self.assertEqual(initial['number'], '1')
        self.assertEqual(initial['period_start'], self.contract.start_date)
        self.assertEqual(initial['description'], 'комплектация товаров')
        self.assertEqual(initial['amount'], self.contract.gross)
        self.assertEqual(initial['amount_words'], amount_in_words(self.contract.gross))
        self.assertTrue(initial['result'] and initial['remarks'])
        # сохраняем как есть, но с другой суммой и без суммы прописью — прописью посчитается
        data = {key: value for key, value in initial.items()}
        data.update(amount='230.24', amount_words='', quantity='2 смены')
        self.assertEqual(self.client.post(url, data).status_code, 302)
        act = self.contract.acts.get()
        self.assertEqual(act.amount_words, 'двести тридцать белорусских рублей 24 копейки')
        # следующий акт — со следующим номером и с дня после предыдущего периода
        initial = self.client.get(url).context['form'].initial
        self.assertEqual(initial['number'], '2')
        self.assertEqual(initial['period_start'], act.period_end + timedelta(days=1))

    def test_date_inputs_use_iso_format(self):
        self.client.force_login(self.alfa)
        response = self.client.get(reverse('gpd:edit', args=[self.contract.pk]))
        self.assertContains(response, f'value="{self.contract.start_date:%Y-%m-%d}"')

    def test_act_template_for_contract_kind_and_reference(self):
        from .views import act_template
        # эталонный акт — для всех договоров
        self.assertEqual(act_template(self.org, self.wb), self.act_template)
        self.assertEqual(act_template(self.org, self.ozon), self.act_template)
        # свой акт для WB: WB — по нему, ОЗОН — по эталонному
        wb_act = self.add_template(self.org, 'Акт WB', kind='act', data=ACT_DOCX)
        wb_act.for_contract = self.wb
        wb_act.save()
        self.assertEqual(act_template(self.org, self.wb), wb_act)
        self.assertEqual(act_template(self.org, self.ozon), self.act_template)
        # привязку задают в форме образца; у образца договора она сбрасывается
        self.client.force_login(self.alfa)
        url = reverse('gpd:template_edit', args=[self.act_template.pk])
        page = self.client.get(url)
        self.assertContains(page, '⭐ Эталонный')
        self.assertContains(page, '🔗 К какому договору')
        self.client.post(url, {'name': 'Акт', 'for_contract': self.ozon.pk, 'is_active': 'on'})
        self.act_template.refresh_from_db()
        self.assertEqual(self.act_template.for_contract, self.ozon)
        self.client.post(reverse('gpd:template_edit', args=[self.wb.pk]), {
            'name': 'WB', 'counterparty': 'WB', 'second_rate_label': 'WB комплектация',
            'for_contract': self.ozon.pk, 'is_active': 'on',
        })
        self.wb.refresh_from_db()
        self.assertIsNone(self.wb.for_contract)
        settings_page = self.client.get(reverse('gpd:settings'))
        self.assertContains(settings_page, '🔗 к договору «ОЗОН»')
