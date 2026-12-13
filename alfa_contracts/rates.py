"""Расчёт сумм договора подряда от суммы «к выплате».

Порядок совпадает с тем, как суммы считались в договорах вручную:
стоимость = к выплате / (1 − ПН − ФСЗН), взнос ФСЗН = стоимость × ставка,
подоходный налог — остаток, чтобы стоимость − налог − взнос ровно давали «к выплате».
Пример при 13% и 1%: 99,00 → 115,12 / 14,97 / 1,15; 132,00 → 153,49 / 19,96 / 1,53.
"""
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal('0.01')


def split_net(net, tax_rate, social_rate):
    """Возвращает (стоимость, подоходный налог, взнос ФСЗН) для суммы к выплате."""
    net = Decimal(net)
    share = 1 - (Decimal(tax_rate) + Decimal(social_rate)) / 100
    gross = (net / share).quantize(CENT, ROUND_HALF_UP)
    social = (gross * Decimal(social_rate) / 100).quantize(CENT, ROUND_HALF_UP)
    tax = gross - net - social
    return gross, tax, social
