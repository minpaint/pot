"""
👔 Форма для должностей с ограничением по организациям

Использует автодополнение для выбора организации, подразделения, отдела,
а также документов и оборудования, связанных с должностью.
Данные фильтруются по разрешённым организациям из профиля пользователя. 🚀
"""

from django import forms
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Submit
from dal import autocomplete
from directory.models import Position, StructuralSubdivision, Department
from .mixins import OrganizationRestrictionFormMixin


class PositionForm(OrganizationRestrictionFormMixin, forms.ModelForm):
    harmful_factors = forms.ModelMultipleChoiceField(
        label='Вредные факторы медосмотров', required=False, queryset=None,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = Position
        # Вредные факторы редактируются отдельно (своя периодичность и отключение по фактору):
        # в форме их нет на странице, и сохранение стирало бы их у должности
        exclude = ['medical_harmful_factors']
        widgets = {
            'organization': autocomplete.ModelSelect2(
                url='directory:organization-autocomplete',
                attrs={'data-placeholder': '🏢 Выберите организацию...'}
            ),
            'subdivision': autocomplete.ModelSelect2(
                url='directory:subdivision-autocomplete',
                forward=['organization'],
                attrs={'data-placeholder': '🏭 Выберите подразделение...'}
            ),
            'department': autocomplete.ModelSelect2(
                url='directory:department-autocomplete',
                forward=['subdivision'],
                attrs={
                    'data-placeholder': '📂 Выберите отдел...',
                    'data-minimum-input-length': 0
                }
            ),
            'documents': autocomplete.ModelSelect2Multiple(
                url='directory:document-autocomplete',
                forward=['organization'],
                attrs={'data-placeholder': '📄 Выберите документы...'}
            ),
            'equipment': autocomplete.ModelSelect2Multiple(
                url='directory:equipment-autocomplete',
                forward=['organization', 'subdivision', 'department'],
                attrs={'data-placeholder': '⚙️ Выберите оборудование...'}
            ),
            'responsibility_types': forms.CheckboxSelectMultiple,
            'contract_work_name': forms.Textarea(attrs={'rows': 2}),
            'contract_safety_instructions': forms.Textarea(attrs={'rows': 2}),
            'safety_instructions_numbers': forms.TextInput(),
            'company_vehicle_instructions': forms.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        from deadline_control.models import HarmfulFactor
        from directory.signals import get_harmful_factors_for_position
        self.fields['harmful_factors'].queryset = HarmfulFactor.objects.order_by('short_name')
        # Виды ответственности: активные и уже назначенные должности
        responsibility = self.fields['responsibility_types']
        current = self.instance.responsibility_types.all() if self.instance.pk else responsibility.queryset.none()
        responsibility.queryset = (responsibility.queryset.filter(is_active=True) | current).distinct().order_by('order', 'name')
        if self.instance.pk:
            self.initial['harmful_factors'] = list(
                get_harmful_factors_for_position(self.instance).values_list('pk', flat=True)
            )

        # 🎨 Настройка crispy-forms
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.add_input(Submit('submit', '💾 Сохранить'))

        def _get_selected_id(field_name):
            if self.is_bound:
                value = self.data.get(field_name)
            else:
                value = None
            if not value:
                value = self.initial.get(field_name)
            if not value:
                current_obj = getattr(self.instance, field_name, None)
                value = getattr(current_obj, 'pk', None)
            if value in (None, "", "None"):
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return value

        def _ensure_in_queryset(field_name, qs):
            current_obj = getattr(self.instance, field_name, None)
            current_id = getattr(current_obj, 'pk', None)
            if current_id and not qs.filter(pk=current_id).exists():
                qs = qs | qs.model.objects.filter(pk=current_id)
            self.fields[field_name].queryset = qs

        allowed_orgs = self.fields['organization'].queryset
        allowed_orgs_count = allowed_orgs.count()

        # ModelSelect2 uses AJAX and ignores the form's queryset restriction.
        # Switch to plain Select when restricted to 1 org so the dropdown only
        # shows that org instead of all organizations from the autocomplete endpoint.
        if allowed_orgs_count == 1:
            self.fields['organization'].widget = forms.Select(
                attrs={'class': 'form-select'},
                choices=self.fields['organization'].choices,
            )

        if not self.is_bound and allowed_orgs_count == 1 and not self.initial.get('organization'):
            self.initial['organization'] = allowed_orgs.first().pk

        organization_id = _get_selected_id('organization')
        subdivision_id = _get_selected_id('subdivision')
        department_id = _get_selected_id('department')

        if organization_id:
            subdivision_qs = StructuralSubdivision.objects.filter(
                organization_id=organization_id,
                organization__in=allowed_orgs
            )
        else:
            subdivision_qs = StructuralSubdivision.objects.none()
        _ensure_in_queryset('subdivision', subdivision_qs)

        if subdivision_id:
            department_qs = Department.objects.filter(subdivision_id=subdivision_id)
            if organization_id:
                department_qs = department_qs.filter(organization_id=organization_id)
        else:
            department_qs = Department.objects.none()
        _ensure_in_queryset('department', department_qs)

        docs_qs = self.fields['documents'].queryset
        equip_qs = self.fields['equipment'].queryset
        if organization_id:
            docs_qs = docs_qs.filter(organization_id=organization_id)
            equip_qs = equip_qs.filter(organization_id=organization_id)
            if department_id:
                equip_qs = equip_qs.filter(department_id=department_id)
            elif subdivision_id:
                equip_qs = equip_qs.filter(subdivision_id=subdivision_id)
        else:
            docs_qs = docs_qs.none()
            equip_qs = equip_qs.none()

        if self.instance.pk:
            docs_qs = docs_qs | self.instance.documents.all()
            equip_qs = equip_qs | self.instance.equipment.all()

        self.fields['documents'].queryset = docs_qs.distinct()
        self.fields['equipment'].queryset = equip_qs.distinct()


    def save(self, commit=True):
        position = super().save(commit)
        if commit and 'harmful_factors' in self.changed_data:
            self.save_harmful_factors(position)
        return position

    def save_harmful_factors(self, position):
        """Выбранные факторы — свои нормы медосмотров должности.

        Существующие записи не удаляются, а отключаются: у них своя периодичность и заметки.
        """
        from deadline_control.models import PositionMedicalFactor
        chosen = {factor.pk for factor in self.cleaned_data['harmful_factors']}
        existing = {pmf.harmful_factor_id: pmf for pmf in PositionMedicalFactor.objects.filter(position=position)}
        for factor_id, pmf in existing.items():
            disabled = factor_id not in chosen
            if pmf.is_disabled != disabled:
                pmf.is_disabled = disabled
                pmf.save(update_fields=['is_disabled'])
        for factor_id in chosen - existing.keys():
            PositionMedicalFactor.objects.create(position=position, harmful_factor_id=factor_id)
        if not position.medical_norms_overridden:
            position.medical_norms_overridden = True
            position.save(update_fields=['medical_norms_overridden'])
