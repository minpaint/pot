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


def plural(number, one, few, many):
    """Форма слова для числа: 1 рубль, 2 рубля, 5 рублей."""
    number = abs(int(number))
    if number % 10 == 1 and number % 100 != 11:
        return one
    if 2 <= number % 10 <= 4 and not 12 <= number % 100 <= 14:
        return few
    return many


def amount_in_words(amount):
    """115.12 → «сто пятнадцать белорусских рублей 12 копеек»."""
    from num2words import num2words

    amount = Decimal(amount).quantize(CENT, ROUND_HALF_UP)
    rubles = int(amount)
    kopecks = int((amount - rubles) * 100)
    rubles_word = plural(rubles, 'белорусский рубль', 'белорусских рубля', 'белорусских рублей')
    kopecks_word = plural(kopecks, 'копейка', 'копейки', 'копеек')
    return f'{num2words(rubles, lang="ru")} {rubles_word} {kopecks:02d} {kopecks_word}'
