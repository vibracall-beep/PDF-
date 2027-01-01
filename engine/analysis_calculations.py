"""Verified, opt-in spreadsheet calculations for local document reviews.

Plans are constructed by the analysis code directly from recognized operands.
No formula, cell address, function name or sheet name comes from a PDF.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from xml.etree import ElementTree as ET

from analysis_values import money


@dataclass(frozen=True)
class Operand:
    source: dict
    value: Decimal
    label: str
    currency: bool = False


@dataclass(frozen=True)
class Calculation:
    kind: str
    operation: str
    currency: bool
    left: Operand
    right: Operand | None = None


# Excel has a 15-digit decimal input limit. Integer cent arithmetic keeps the
# spreadsheet independent of binary fractional rounding, even for 0.005 BRL.
_MAX_CENTS = 999_999_999_999_999
_MAX_INPUT = Decimal(_MAX_CENTS) / 100
_STATUS = "Revisar"
_SHEET = "Conferência dinâmica"


def _cents(value):
    n = value * 100
    if not n.is_finite() or n != n.to_integral_value():
        raise ValueError('Valor sem representação exata em centavos.')
    return int(n)


def _verified(row, plan):
    """Check the result independently with integers before making any formula."""
    if not plan:
        return False
    amount, expected, delta = (_cents(Decimal(row[key])) for key in ('amount', 'reference', 'delta'))
    a = _cents(plan.left.value)
    b = _cents(plan.right.value) if plan.right else 0
    op = plan.operation
    if (op == 'reference') != (plan.right is None):
        raise ValueError('Quantidade inválida de parcelas na conferência.')
    if op == 'reference':
        calculated = a
    elif op == 'add':
        calculated = a + b
    elif op == 'subtract':
        calculated = a - b
    elif op == 'deduct':
        calculated = a - abs(b)
    elif op == 'multiply':
        product = a * b
        calculated = (abs(product) + 50) // 100 * (-1 if product < 0 else 1)
    else:
        raise ValueError('Operação de conferência inválida.')
    if calculated != expected or amount - calculated != delta:
        raise ValueError('O cálculo da planilha diverge da conferência decimal.')
    return (all(abs(x) <= _MAX_CENTS for x in (a, b, amount, expected, delta)) and
            (op != 'multiply' or abs(a*b) <= _MAX_CENTS))


def _expression(number, op):
    # Only closed arithmetic templates and local A1 coordinates are emitted.
    # Check edited inputs too; a cleared cell must never turn into a zero.
    def cents(col):
        return f'ROUND({col}{number}*100,0)'

    def guarded(columns, raw, multiply=False):
        checks = []
        for col in columns:
            cell = f'{col}{number}'
            checks.extend((f'ISNUMBER({cell})', f'ABS({cell})<={_MAX_INPUT}', f'ROUND({cell},2)={cell}'))
        checks.append(f'ABS({raw})<={_MAX_CENTS}')
        result = f'ROUND(({raw})/100,0)' if multiply else f'({raw})'
        return f'=IFERROR(IF(AND({",".join(checks)}),{result}/100,"{_STATUS}"),"{_STATUS}")'

    e, f = cents('E'), cents('F')
    raw = {'add': e+'+'+f, 'subtract': e+'-'+f, 'deduct': e+'-ABS('+f+')',
           'multiply': e+'*'+f, 'reference': e}[op]
    reference = guarded('E' if op == 'reference' else 'EF', raw, op == 'multiply')
    delta = guarded('DG', cents('D')+'-'+cents('G'))
    status = (f'=IFERROR(IF(ISNUMBER(H{number}),IF(H{number}=0,"Confere","Diferença"),'
              f'"{_STATUS}"),"{_STATUS}")')
    return reference, delta, status


def _eligible(report):
    return [row for row in report['rows'] if row['topic'] in ('check', 'comparison') and 'delta' in row]


def _cache(row):
    return (Decimal(row['reference']), Decimal(row['delta']),
            'Confere' if Decimal(row['delta']) == 0 else 'Diferença')


def write_sheet(workbook, report, plans, *, literal, table, banner, styles):
    """Add the working sheet. Static observations remain unchanged on all tabs."""
    rows = _eligible(report)
    sheet = workbook.add_worksheet(_SHEET)
    sheet.set_tab_color('#008273')
    title, notes, copy, attention, monospaced = styles
    banner(sheet, 0, 8, 'Conferência dinâmica  |  PDF', title)
    banner(sheet, 1, 8, 'Edite as células azuis com até duas casas decimais. O resultado compara o valor lido com a referência recalculada. As outras abas preservam a análise original.', notes)
    banner(sheet, 2, 8, 'Só “Equação impressa” reproduz uma conta escrita no PDF. As demais conferências seguem regras indicadas na coluna Método. R$ identifica valores em reais. Confira escalas e períodos.', notes)
    fields = ['Origem do cálculo', 'Indicador', 'Período ou data', 'Valor lido', 'Entrada 1', 'Entrada 2',
              'Referência', 'Diferença', 'Conferência', 'Nº PDF', 'Página', 'Linha', 'Trecho do documento',
              'Entrada 1 e origem', 'Entrada 2 e origem', 'Método']
    widths = [22, 23, 16, 24, 24, 24, 24, 24, 16, 9, 10, 9, 62, 58, 58, 54]
    table(sheet, 3, fields, widths, 2)
    if not rows:
        banner(sheet, 4, 8, 'Sem cálculos com resultado e referência numérica nesta análise. Consulte os achados nas outras abas.', attention)
        return rows
    sheet.autofilter(3, 0, 3 + len(rows), len(fields) - 1)
    sheet.set_zoom(85)
    number_formats = {}
    for role, foreground, background in [('input', '#004A87', '#E6F3FF'), ('result', '#004C40', '#E5F7F1'),
                                         ('fixed', '#4C5560', '#F1F4F7')]:
        for currency in (True, False):
            prefix = '"R$" ' if currency else ''
            number_formats[role, currency] = workbook.add_format({
                'num_format': f'{prefix}#,##0.00;[Red]({prefix}#,##0.00);{prefix}0.00',
                'valign': 'top', 'font_color': foreground, 'bg_color': background})
    for status, foreground, background in [('Diferença', '#A11116', '#FFE5E5'), ('Confere', '#004C40', '#E5F7F1'),
                                           (_STATUS, '#994004', '#FFF0C8')]:
        sheet.conditional_format(4, 8, 3 + len(rows), 8, {'type': 'cell', 'criteria': '==', 'value': '"'+status+'"',
                                 'format': workbook.add_format({'font_color': foreground, 'bg_color': background})})

    def numeric(r, c, value, role, currency):
        if abs(value) > _MAX_INPUT:
            literal(sheet, r, c, money(value), monospaced)
        elif sheet.write_number(r, c, value, number_formats[role, currency]) != 0:
            raise ValueError('Falha ao gravar uma entrada de conferência.')

    for r, row in enumerate(rows, 4):
        src = row['source']
        sheet.set_row(r, 72)
        plan = plans.get(row['id'])
        active = _verified(row, plan)
        literal(sheet, r, 0, plan.kind if plan else 'Somente leitura')
        literal(sheet, r, 1, row['title'])
        literal(sheet, r, 2, row.get('period') or row.get('date', ''))
        currency = bool(plan and plan.currency)
        role = 'input' if active else 'fixed'
        numeric(r, 3, Decimal(row['amount']), role, currency)
        if plan:
            for j, operand in enumerate((plan.left, plan.right)):
                if operand is None:
                    continue
                witness = operand.source
                numeric(r, 4+j, operand.value, role, operand.currency)
                literal(sheet, r, 13+j, f'{operand.label} · PDF {witness["document"]} · página {witness["page"]} · '
                        f'linha {witness["line"]}\n{witness["text"]}')
        if active:
            cached = _cache(row)
            reference_currency = plan.left.currency if plan.operation == 'reference' else currency
            fmts = [number_formats['result', reference_currency], number_formats['result', currency and reference_currency], copy]
            for col, (expression, value, style) in enumerate(zip(_expression(r+1, plan.operation), cached, fmts), 6):
                if sheet.write_formula(r, col, expression, style, value) != 0:
                    raise ValueError('Falha ao gravar uma fórmula de conferência.')
            method = row['note']
        else:
            numeric(r, 6, Decimal(row['reference']), 'fixed', currency)
            numeric(r, 7, Decimal(row['delta']), 'fixed', currency)
            literal(sheet, r, 8, 'Sem fórmula', attention)
            reason = ('O cálculo excede a precisão segura do Excel.' if plan else
                      'Composição ou sinal sem confirmação direta no texto.')
            method = reason + ' ' + row['note']
        for j, field in enumerate(('document', 'page', 'line'), 9):
            sheet.write_number(r, j, src[field])
        literal(sheet, r, 12, src['text'])
        literal(sheet, r, 15, method)
    return rows


def verify_sheet(archive, rows, plans):
    """Re-read typed operands, formulas and cached results before publishing."""
    ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    # The working sheet is always created immediately after Fontes.
    with archive.open('xl/worksheets/sheet2.xml') as stream:
        seen = set()
        for _, element in ET.iterparse(stream, events=('end',)):
            if element.tag != ns+'row':
                continue
            number = int(element.attrib['r'])
            actual = [(c.get('r'), c.findtext(ns+'f'), c.findtext(ns+'v'))
                      for c in element.findall(ns+'c') if c.find(ns+'f') is not None]
            expected = []
            if 5 <= number < 5 + len(rows):
                row = rows[number-5]
                plan = plans.get(row['id'])
                if _verified(row, plan):
                    if number in seen:
                        raise ValueError('Linha de conferência duplicada na planilha.')
                    seen.add(number)
                    cells = {cell.get('r'): cell for cell in element.findall(ns+'c')}
                    operands = [Decimal(row['amount']), plan.left.value]
                    if plan.right:
                        operands.append(plan.right.value)
                    for col, value in zip('DEF', operands):
                        cell = cells.get(f'{col}{number}')
                        if (cell is None or cell.get('t', 'n') != 'n' or cell.find(ns+'v') is None
                                or Decimal(cell.findtext(ns+'v')) != value):
                            raise ValueError('Uma entrada numérica perdeu precisão ou mudou de tipo na planilha.')
                    expressions = _expression(number, plan.operation)
                    expected = [(f'{col}{number}', expr[1:], str(v)) for col, expr, v in zip('GHI', expressions, _cache(row))]
            element.clear()
            if actual != expected:
                raise ValueError('A fórmula ou seu resultado na planilha não passou na verificação.')
    if len(seen) != sum(_verified(row, plans.get(row['id'])) for row in rows):
        raise ValueError('Uma fórmula de conferência está ausente da planilha.')
