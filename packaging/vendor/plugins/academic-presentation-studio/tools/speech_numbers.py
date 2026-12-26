"""Number wording shared between scientific result checks and synthesis."""

VI = 'không một hai ba bốn năm sáu bảy tám chín'.split()
EN = ('zero one two three four five six seven eight nine ten eleven twelve thirteen '
      'fourteen fifteen sixteen seventeen eighteen nineteen').split()

def three_digits(n, language, leading=False):
    head, tail = divmod(n, 100)
    tens, ones = divmod(tail, 10)
    if language == 'en':
        prefixes = ['', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety']
        hundreds = f'{EN[head]} hundred ' if head else ''
        ending = EN[tail] if tail < 20 else prefixes[tens] + (f' {EN[ones]}' if ones else '')
        return (hundreds + (ending if tail or not head else '')).strip()
    words = []
    if head or leading:
        words.extend((VI[head], 'trăm'))
    if tens == 0 and ones and words:
        words.append('linh')
    if tens == 1:
        words.append('mười')
    elif tens:
        words.extend((VI[tens], 'mươi'))
    ending = 'mốt' if ones == 1 and tens > 1 else 'lăm' if ones == 5 and tens else VI[ones]
    if ones or not n:
        words.append(ending)
    return ' '.join(words)


def spoken(value, language):
    digits, _, fraction = format(abs(value), 'f').partition('.')
    scales = ('', 'thousand', 'million', 'billion') if language == 'en' else ('', 'nghìn', 'triệu', 'tỷ')
    groups = []
    n = int(digits)
    for scale in scales:
        n, current = divmod(n, 1000)
        if current:
            groups.append(' '.join(filter(None, [three_digits(current, language, bool(n)), scale])))
    lexicon = EN if language == 'en' else VI
    words = ' '.join(reversed(groups)) or lexicon[0]
    if fraction:
        words += (' point ' if language == 'en' else ' phẩy ') + ' '.join(lexicon[int(d)] for d in fraction)
    return (('minus ' if language == 'en' else 'âm ') if value < 0 else '') + words
