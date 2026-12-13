// Сумма прописью в белорусских рублях — так же, как на сервере (rates.amount_in_words):
// 115.12 → «сто пятнадцать белорусских рублей 12 копеек»
(function (root) {
    const ONES = ['', 'один', 'два', 'три', 'четыре', 'пять', 'шесть', 'семь', 'восемь', 'девять'];
    const ONES_F = ['', 'одна', 'две', 'три', 'четыре', 'пять', 'шесть', 'семь', 'восемь', 'девять'];
    const TEENS = ['десять', 'одиннадцать', 'двенадцать', 'тринадцать', 'четырнадцать', 'пятнадцать',
        'шестнадцать', 'семнадцать', 'восемнадцать', 'девятнадцать'];
    const TENS = ['', '', 'двадцать', 'тридцать', 'сорок', 'пятьдесят', 'шестьдесят', 'семьдесят',
        'восемьдесят', 'девяносто'];
    const HUNDREDS = ['', 'сто', 'двести', 'триста', 'четыреста', 'пятьсот', 'шестьсот', 'семьсот',
        'восемьсот', 'девятьсот'];
    const SCALES = [  // [один, два-четыре, много, женский род]
        null,
        ['тысяча', 'тысячи', 'тысяч', true],
        ['миллион', 'миллиона', 'миллионов', false],
        ['миллиард', 'миллиарда', 'миллиардов', false],
    ];

    function plural(n, one, few, many) {
        n = Math.abs(n);
        if (n % 10 === 1 && n % 100 !== 11) return one;
        if (n % 10 >= 2 && n % 10 <= 4 && !(n % 100 >= 12 && n % 100 <= 14)) return few;
        return many;
    }

    function triple(n, feminine) {
        const words = [HUNDREDS[Math.floor(n / 100)]];
        const rest = n % 100;
        if (rest >= 10 && rest < 20) {
            words.push(TEENS[rest - 10]);
        } else {
            words.push(TENS[Math.floor(rest / 10)]);
            words.push((feminine ? ONES_F : ONES)[rest % 10]);
        }
        return words.filter(Boolean).join(' ');
    }

    function integerWords(n) {
        if (n === 0) return 'ноль';
        const parts = [];
        for (let scale = 0; n > 0; scale++, n = Math.floor(n / 1000)) {
            const chunk = n % 1000;
            if (!chunk) continue;
            const info = SCALES[scale];
            let words = triple(chunk, info ? info[3] : false);
            if (info) words += ' ' + plural(chunk, info[0], info[1], info[2]);
            parts.unshift(words);
        }
        return parts.join(' ');
    }

    function amountInWords(value) {
        const cents = Math.round(parseFloat(String(value).replace(',', '.')) * 100);
        if (!isFinite(cents) || cents < 0) return '';
        const rubles = Math.floor(cents / 100);
        const kopecks = cents % 100;
        return integerWords(rubles) + ' '
            + plural(rubles, 'белорусский рубль', 'белорусских рубля', 'белорусских рублей') + ' '
            + String(kopecks).padStart(2, '0') + ' ' + plural(kopecks, 'копейка', 'копейки', 'копеек');
    }

    root.gpdAmountInWords = amountInWords;
    if (typeof module !== 'undefined') module.exports = amountInWords;
})(typeof window !== 'undefined' ? window : globalThis);
