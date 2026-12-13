"""Нормы выдачи СИЗ должности: редактирование в окне на форме должности (без админки)."""
import json

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from directory.models import Position, SIZ, SIZNorm
from directory.utils.permissions import AccessControlHelper


def norm_items(norms):
    """Нормы для окна редактирования и списка на форме."""
    return [
        {
            'id': getattr(norm, 'pk', None) if isinstance(norm, SIZNorm) else None,
            'siz': norm.siz_id, 'siz_name': norm.siz.name, 'unit': norm.siz.unit or '',
            'wear_period': norm.siz.wear_period, 'quantity': norm.quantity, 'condition': norm.condition,
        }
        for norm in norms
    ]


@login_required
@require_POST
def save_position_siz_norms(request, pk):
    """Заменяет нормы СИЗ должности присланным списком; должность получает «свои нормы СИЗ».

    Пустой список — СИЗ должности не положены. Строки, которых больше нет в списке,
    удаляются по id и только у этой должности.
    """
    position = get_object_or_404(Position, pk=pk)
    if not AccessControlHelper.can_access_object(request.user, position):
        return JsonResponse({'error': 'Нет доступа к должности.'}, status=403)
    try:
        rows = json.loads(request.body or b'{}').get('norms', [])
        assert isinstance(rows, list)
    except (ValueError, AssertionError):
        return JsonResponse({'error': 'Неверные данные.'}, status=400)

    known = set(SIZ.objects.filter(pk__in=[row.get('siz') for row in rows if str(row.get('siz', '')).isdigit()])
                .values_list('pk', flat=True))
    cleaned, seen = [], set()
    for index, row in enumerate(rows, start=1):
        siz_id = int(row['siz']) if str(row.get('siz', '')).isdigit() else None
        if siz_id not in known:
            return JsonResponse({'error': f'Строка {index}: выберите СИЗ.'}, status=400)
        try:
            quantity = int(row.get('quantity') or 1)
        except (TypeError, ValueError):
            quantity = 0
        if quantity < 1:
            return JsonResponse({'error': f'Строка {index}: количество должно быть не меньше 1.'}, status=400)
        condition = str(row.get('condition') or '').strip()[:255]
        if (siz_id, condition) in seen:
            continue  # повтор той же позиции с тем же условием
        seen.add((siz_id, condition))
        norm_id = row.get('id') if str(row.get('id', '')).isdigit() else None
        cleaned.append({'id': int(norm_id) if norm_id else None, 'siz_id': siz_id,
                        'quantity': quantity, 'condition': condition})

    with transaction.atomic():
        existing = {norm.pk: norm for norm in SIZNorm.objects.select_for_update().filter(position=position)}
        # строка, у которой сменили СИЗ или условие, пересоздаётся: иначе при перестановке
        # двух строк временно нарушилась бы уникальность (должность, СИЗ, условие)
        for row in cleaned:
            norm = existing.get(row['id'])
            if norm and (norm.siz_id, norm.condition) != (row['siz_id'], row['condition']):
                row['id'] = None
        keep = {row['id'] for row in cleaned if row['id'] in existing}
        for norm_id in existing.keys() - keep:
            SIZNorm.objects.filter(pk=norm_id, position=position).delete()
        for order, row in enumerate(cleaned, start=1):
            norm = existing.get(row['id']) or SIZNorm(position=position)
            norm.siz_id, norm.quantity, norm.condition, norm.order = (
                row['siz_id'], row['quantity'], row['condition'], order,
            )
            norm.save()
        Position.objects.filter(pk=position.pk).update(siz_norms_overridden=True)

    norms = SIZNorm.objects.filter(position=position).select_related('siz').order_by('condition', 'order')
    return JsonResponse({'norms': norm_items(norms)})
