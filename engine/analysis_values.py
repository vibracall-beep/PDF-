"""Conservative PT-BR lexical helpers for the local, source-cited review."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
import unicodedata


def fold(text):
    return ''.join(ch for ch in unicodedata.normalize('NFD', text.casefold())
                   if not unicodedata.combining(ch))


def money(value):
    """Decimal in the interchange schema. No binary floating point in checks."""
    return f'{value if value else Decimal(0):.2f}'


# Do not try to infer the decimal separator or convert a percentage to reais.
# A bare ungrouped integer is only an amount in a typed report column.
_GROUP = r'(?:[0-9]{1,3}(?:\.[0-9]{3}){1,5}|[0-9]{1,18})'
_VALUE = re.compile(
    r'(?<![\w.,/])(?P<paren>\()?[ ]?(?P<first>[-−+]?) ?(?P<currency>R\$|BRL\b)? ?'
    r'(?P<second>[-−+]?) ?(?P<number>' + _GROUP + r')(?P<decimal>,[0-9]{2})?'
    r'(?(paren) ?\))(?P<suffix> ?[CD](?!\w)|[-−](?!\w))?(?!\w|[.,/][0-9]| ?[%‰])', re.I)
_FOREIGN = re.compile(r'(?:[€£¥$]|\b(?:EUR|USD|GBP|JPY|CHF|CNY)) *[-+−(]? *$', re.I)


@dataclass(frozen=True)
class Amount:
    start: int
    end: int
    value: Decimal
    marked: bool
    currency: bool
    decimal: bool


def amounts(text, *, integers=False):
    """Return only unambiguous numeric forms. Never evaluate text as an expression."""
    result = []
    for match in _VALUE.finditer(text):
        g = match.groupdict()
        if not (integers or g['decimal'] or g['currency']):
            continue
        before = text[max(0, match.start()-18):match.start()]
        after = text[match.end():match.end()+16]
        if not g['currency'] and (_FOREIGN.search(before) or re.match(r' ?(?:EUR|USD|GBP|JPY|CHF|CNY)\b', after, re.I)):
            continue
        # A space can be a thousands separator in imported reports. Decline
        # ambiguous groups rather than reporting only the trailing digits.
        if g['currency'] and not g['decimal'] and re.match(r' [0-9]{3},[0-9]{2}\b', after):
            continue
        if (g['decimal'] and not g['currency'] and len(g['number']) == 3 and
                re.search(r'(?:R\$|BRL) ?[0-9]{1,3} $', before, re.I)):
            continue
        # Disallow a second sign and a suffix contradicting an explicit sign.
        prefix = g['first'] or g['second']
        if (g['first'] and g['second']) or (prefix and g['paren']):
            continue
        minus = bool(g['paren']) or prefix in ('-', '−')
        suffix = (g['suffix'] or '').strip().upper()
        if suffix in ('-', '−'):
            suffix = 'D'
        if (suffix == 'C' and minus) or (suffix == 'D' and prefix == '+'):
            continue
        sign = -1 if minus or suffix == 'D' else 1
        number = Decimal(g['number'].replace('.', '') + (g['decimal'] or '').replace(',', '.'))
        result.append(Amount(match.start(), match.end(), sign * number,
                             bool(prefix or g['paren'] or suffix), bool(g['currency']), bool(g['decimal'])))
    return result


_SMALL = dict(zip(('zero um dois tres quatro cinco seis sete oito nove dez onze doze treze '
                   'quatorze quinze dezesseis dezessete dezoito dezenove').split(), range(20)))
_SMALL.update(uma=1, duas=2, catorze=14, dezasseis=16, dezassete=17, dezanove=19)
_TENS = dict(zip('vinte trinta quarenta cinquenta sessenta setenta oitenta noventa'.split(), range(20, 100, 10)))
_HUNDREDS = dict(zip(('cento duzentos trezentos quatrocentos quinhentos seiscentos '
                      'setecentos oitocentos novecentos').split(), range(100, 1000, 100)))
_HUNDREDS.update({key[:-2] + 'as': value for key, value in list(_HUNDREDS.items()) if value > 100})
_SCALES = {'mil': 10**3, 'milhao': 10**6, 'milhoes': 10**6, 'bilhao': 10**9,
           'bilhoes': 10**9, 'trilhao': 10**12, 'trilhoes': 10**12}


def _group(words):
    """Recognized groups 0–999 only. Reject fragments and unknown words."""
    if words == ['cem']:
        return 100
    if len(words) == 1:
        token = words[0]
        if token in _SMALL:
            return _SMALL[token]
        if token in _TENS:
            return _TENS[token]
        if token != 'cento' and token in _HUNDREDS:
            return _HUNDREDS[token]
    if len(words) == 3 and words[0] in _TENS and words[1] == 'e' and 1 <= _SMALL.get(words[2], -1) < 10:
        return _TENS[words[0]] + _SMALL[words[2]]
    if len(words) in (3, 5) and words[0] in _HUNDREDS and words[1] == 'e':
        partial = _group(words[2:])
        if 0 < partial < 100:
            return _HUNDREDS[words[0]] + partial
    raise ValueError('Grupo numérico por extenso não reconhecido.')


def _integer(words):
    if not words:
        raise ValueError('Número por extenso ausente.')
    result, last, part = 0, 10**15, []
    for token in words:
        if token not in _SCALES:
            part.append(token)
            continue
        scale = _SCALES[token]
        if scale >= last or (not part and token != 'mil'):
            raise ValueError('Escala por extenso inválida.')
        if result and part[:1] == ['e']:
            part = part[1:]
        group = _group(part) if part else 1
        if group <= 0:
            raise ValueError('Grupo nulo antes de escala.')
        result += group * scale
        last, part = scale, []
    if part:
        if result and part[:1] == ['e']:
            part = part[1:]
        result += _group(part)
    return result


def written_amount(phrase):
    """Read a complete monetary expression, or return None on uncertainty."""
    text = fold(phrase.strip(' .:'))
    if not text or len(text) > 300 or not re.fullmatch(r'[a-z ,]+', text):
        return None
    words = text.replace(',', ' ').split()
    negative = words[:1] == ['menos']
    if negative:
        words = words[1:]
    if not words:
        return None
    real = next((i for i, t in enumerate(words) if t in ('real', 'reais')), None)
    try:
        whole = cents = 0
        if real is not None:
            main = words[:real]
            if main[-1:] == ['de']:
                main = main[:-1]
                if not main or _SCALES.get(main[-1], 0) < 10**6:
                    return None
            whole = _integer(main)
            words = words[real+1:]
            if words:
                if words[:1] != ['e'] or len(words) < 3:
                    return None
                words = words[1:]
        if words:
            if words[-1] not in ('centavo', 'centavos'):
                return None
            cents = _group(words[:-1])
            if cents > 99:
                return None
        elif real is None:
            return None
        return (whole * Decimal(100) + cents) / (-100 if negative else 100)
    except ValueError:
        return None


def written_after(text, position):
    """Associate only adjacent expressions, never a distant amount in a clause."""
    match = re.match(r'\s*\(\s*(?:por\s+extenso\s*:\s*)?([^()]{1,300})\)', text[position:], re.I)
    if match is None:
        return None
    phrase = match[1].strip()
    return phrase if re.search(r'\b(?:reais|real|centavos?)\b', phrase, re.I) else None


_MONTHS = dict(zip('janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro'.split(),
                   range(1, 13)))
_DATE = re.compile(r'(?<![\w/])(?:(?P<iso>[0-9]{4})-(?P<mo>[0-9]{2})-(?P<dy>[0-9]{2})'
                   r'|(?P<day>[0-9]{1,2})(?P<sep>[./-])(?P<month>[0-9]{1,2})(?P=sep)(?P<year>[0-9]{4})'
                   r'|(?P<d>[0-9]{1,2})[ºo]? de (?P<m>' + '|'.join(_MONTHS) + r') de (?P<y>[0-9]{4}))(?!\w)')


def date_mentions(text):
    for match in _DATE.finditer(fold(text)):
        year = int(match['iso'] or match['year'] or match['y'])
        month = _MONTHS[match['m']] if match['m'] else int(match['mo'] or match['month'])
        day = int(match['dy'] or match['day'] or match['d'])
        try:
            value = date(year, month, day)
        except ValueError:
            value = None
        yield match.group(), value.isoformat() if value else None


# Printed expressions, not spreadsheet formulas. Each token is numeric, with
# a small fixed grammar. Text, calls, references and unsupported syntax fail.
_OPERAND = r'(?:R\$ ?)?(?:[0-9]{1,3}(?:\.[0-9]{3}){1,3}|[0-9]{1,12})(?:,[0-9]{2})?'
_EQUATION = re.compile(r'^(?:[^0-9=]{1,42}: *)?(' + _OPERAND + ') *([+−×x*-]) *(' + _OPERAND +
                       ') *= *(-? ?' + _OPERAND + ')$', re.I)


@dataclass(frozen=True)
class PrintedEquation:
    actual: Decimal
    expected: Decimal
    left: Decimal
    right: Decimal
    operation: str
    currencies: tuple[bool, bool, bool]


def equation_parts(text):
    match = _EQUATION.fullmatch(text)
    if match is None:
        return None
    def value(token):
        return Decimal(re.sub(r'R\$|[. ]', '', token, flags=re.I).replace(',', '.'))
    a, b, result = value(match[1]), value(match[3]), value(match[4])
    with localcontext() as context:
        context.prec = 36
        operation = 'add' if match[2] == '+' else 'subtract' if match[2] in ('-', '−') else 'multiply'
        expected = a+b if operation == 'add' else a-b if operation == 'subtract' else a*b
        expected = expected.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        return PrintedEquation(result, expected, a, b, operation,
                               tuple('R$' in match[i].upper() for i in (4, 1, 3)))


def printed_equation(text):
    equation = equation_parts(text)
    if equation is not None:
        return equation.actual, equation.expected
    return None
