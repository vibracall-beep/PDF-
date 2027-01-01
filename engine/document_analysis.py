"""Offline, deterministic review of Brazilian documents with verifiable sources.

Every finding belongs to a page in a bounded snapshot. No user expression is
evaluated. All calculations use Decimal, and a spreadsheet export must match the
complete reviewed result including the order, search term and input digests.
"""
from collections import defaultdict
from contextlib import contextmanager
from decimal import Decimal
from itertools import zip_longest
import hashlib
import os
from pathlib import Path
import re
import unicodedata

import fitz

from analysis_calculations import Calculation, Operand, verify_sheet, write_sheet
from analysis_values import amounts, date_mentions, equation_parts, fold, money, written_after, written_amount
from ocr_page import _private_write
from pdf_content import _canonical, _source


TOPICS = {
    'summary': 'Resumo', 'contract': 'Cláusulas e obrigações', 'deadline': 'Datas e prazos',
    'amount': 'Valores', 'statement': 'Demonstrativos', 'ledger': 'Extratos',
    'check': 'Conferências', 'comparison': 'Comparação', 'sensitive': 'Dados pessoais',
    'search': 'Pesquisa', 'coverage': 'Cobertura',
}
LEVELS = {'info': 'Referência', 'review': 'Revisar', 'different': 'Diferença', 'matched': 'Confere na amostra'}
MAX_REPORT = 24 * 1024 * 1024
MAX_ROWS = 40_000
MAX_TEXT = 16 * 1024 * 1024
MAX_LINE = 4_096
MAX_TOTAL_LINES = 150_000
MAX_PAGES = 10_000
MAX_DOCS = 25

_OBLIGATIONS = re.compile(
    r'\b(?:devera(?:o)?|deve(?:m)?|obrig[ao](?:m|da|do|dos|das|cao|coes)?|obriga[c]?oes|obrigacao|'
    r'compromete(?:m)?|responsavel|responsabilidade|fica(?:m)? vedad[oa]s?|pagara(?:o)?|'
    r'multa|penalidade|juros|garantia|rescisao|renovacao|reajuste|indeniza(?:cao|r)|'
    r'vigencia|confidencialidade|sigilo|foro|resolucao|honorarios|vencimento|aditivo)\b')
_DEADLINE = re.compile(
    r'\b(?:venc(?:e|era|imento)|prazo|vigencia|ate o dia|data[- ]limite|termo final|'
    r'[0-9]{1,4}(?: \([a-z ]{1,60}\))? (?:horas?|dias?|semanas?|meses|mes|anos?)\b)')
_ORDINALS = {name: str(i) for i, name in enumerate(
    'primeira segunda terceira quarta quinta sexta setima oitava nona decima'.split(), start=1)}
_ORDINALS.update({'decima ' + key: str(10 + int(value)) for key, value in list(_ORDINALS.items())[:9]})
_CLAUSE = re.compile(
    r'^(clausula|artigo|art\.?|item) *(?:n[ºo.]? *)?([0-9]{1,4}(?:\.[0-9]{1,3}){0,3}|'
    + '|'.join(sorted(_ORDINALS, key=len, reverse=True)) + r'|[ivxlcdm]{1,10})[ªº]?(?=\W|$)')
_PERSONAL = {
    'CPF': re.compile(r'(?<!\d)[0-9]{3}\.?[0-9]{3}\.?[0-9]{3}-?[0-9]{2}(?!\d)'),
    'CNPJ': re.compile(r'(?<!\d)[0-9]{2}\.?[0-9]{3}\.?[0-9]{3}/?[0-9]{4}-?[0-9]{2}(?!\d)'),
    'E-mail': re.compile(r'(?<![\w.+-])[\w.+-]{1,80}@[\w.-]{1,160}\.[a-z]{2,24}\b'),
    'Telefone': re.compile(r'(?<!\d)(?:\+55 ?)?\([0-9]{2}\) ?9?[0-9]{4}[- ][0-9]{4}(?!\d)'),
    'Dados bancários': re.compile(r'\b(?:chave pix|agencia bancaria|conta[- ]corrente|dados bancarios)\b'),
    'Endereço': re.compile(r'\b(?:cep ?[:.]? ?[0-9]{5}-?[0-9]{3}|endereco residencial)\b'),
}
_METRICS = {
    'Receita bruta': ('receita bruta', 'vendas brutas', 'receita operacional bruta'),
    'Receita líquida': ('receita liquida', 'receita operacional liquida', 'vendas liquidas'),
    'Custo das vendas': ('cmv', 'cpv', 'csp', 'custo das mercadorias vendidas',
                        'custo dos produtos vendidos', 'custo das vendas', 'custo dos servicos prestados'),
    'Lucro bruto': ('lucro bruto', 'resultado bruto'),
    'Despesas operacionais': ('despesas operacionais',),
    'Despesas administrativas': ('despesas administrativas',),
    'Despesas financeiras': ('despesas financeiras',),
    'Resultado financeiro': ('resultado financeiro',),
    'EBITDA': ('ebitda', 'lajida'), 'EBIT': ('ebit', 'lajir'),
    'Lucro líquido': ('lucro liquido', 'lucro liquido do exercicio', 'lucro liquido do periodo', 'resultado liquido'),
    'Ativo total': ('ativo total', 'total do ativo'),
    'Ativo circulante': ('ativo circulante',), 'Ativo não circulante': ('ativo nao circulante',),
    'Passivo exigível': ('passivo exigivel', 'total do passivo exigivel'),
    'Passivo circulante': ('passivo circulante',), 'Passivo não circulante': ('passivo nao circulante',),
    'Patrimônio líquido': ('patrimonio liquido', 'total do patrimonio liquido'),
    'Caixa': ('caixa', 'caixa e equivalentes de caixa', 'disponibilidades'),
    'Estoques': ('estoques', 'estoque'), 'Clientes': ('clientes', 'contas a receber'),
    'Fornecedores': ('fornecedores', 'contas a pagar'),
    'Capital social': ('capital social',), 'Dividendos': ('dividendos', 'dividendos a pagar'),
    'Fluxo de caixa operacional': ('fluxo de caixa operacional', 'caixa liquido das atividades operacionais'),
}
_METRIC_LOOKUP = {key: label for label, keys in _METRICS.items() for key in keys}
_ENTRY_DATE = re.compile(r'^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[./-][0-9]{1,2}(?:[./-][0-9]{2,4})?)\b')
_OPENING = re.compile(r'\bsaldo (?:inicial|anterior|de abertura)\b')
_CLOSING = re.compile(r'\bsaldo (?:do dia|final|atual|de encerramento|em)\b')
_ACCOUNT = re.compile(r'\b(?:extrato bancario|extrato de conta|extrato de movimentacoes|conta[- ]corrente)\b')
_DEBIT = re.compile(r'\b(?:debito|saque|tarifa|pagamento|compra|pix enviado|pix enviado a|pix saida|transferencia enviada)\b')
_CREDIT = re.compile(r'\b(?:credito|deposito|recebimento|pix recebido|pix entrada|transferencia recebida)\b')
_TOTAL = re.compile(r'^(?:sub ?total|total(?: geral)?)(?:[. :]|$)')


def _clean(text):
    # Preserve readable content while stripping only formatting controls.
    return ' '.join(''.join(' ' if unicodedata.category(c) in ('Cc', 'Cf', 'Cs') else c
                            for c in unicodedata.normalize('NFC', text)).split())


def _clause(text):
    match = _CLAUSE.match(text)
    if not match:
        return None
    number = _ORDINALS.get(match[2], match[2].upper())
    prefix = 'Cláusula' if match[1] == 'clausula' else 'Item' if match[1] == 'item' else 'Artigo'
    return prefix + ' ' + number


def _metric(line):
    first = re.sub(r'^(?:\([=+−-]\)|[=+−-]) *', '', line)
    prefix = re.split(r'[0-9(:$−+-]', first, maxsplit=1)[0].rstrip(' .')
    prefix = re.sub(r' (?:r|brl)$', '', prefix)
    return _METRIC_LOOKUP.get(prefix)


def _periods(text):
    if not re.fullmatch(r'(?:(?:periodo|exercicio|conta|descricao|ano|dre|em reais|r\$|[ |:]){0,32})'
                        r'(?:20[0-9]{2}|19[0-9]{2})(?:[ |]+(?:20[0-9]{2}|19[0-9]{2})){0,11}', text):
        return []
    return re.findall(r'(?:19|20)[0-9]{2}', text)


def _difference_note(old, new):
    if old is None or new is None:
        return 'A seção ganhou ou perdeu linhas. Confira a divisão dos parágrafos e o contexto.'
    changed = []
    left, right = fold(old['text']), fold(new['text'])
    if [item.value for item in amounts(left)] != [item.value for item in amounts(right)]:
        changed.append('valores')
    if list(date_mentions(left)) != list(date_mentions(right)):
        changed.append('datas')
    if _DEADLINE.findall(left) != _DEADLINE.findall(right):
        changed.append('prazos')
    if _OBLIGATIONS.findall(left) != _OBLIGATIONS.findall(right):
        changed.append('obrigações ou condições')
    if re.findall(r'\b(?:nao|sem|vedad[oa]|exceto)\b', left) != re.findall(r'\b(?:nao|sem|vedad[oa]|exceto)\b', right):
        changed.append('negações ou exceções')
    if changed:
        return 'Mudança textual em ' + ', '.join(changed) + '. Confira a seção completa.'
    return 'Diferença textual nesta seção. Confira a diagramação e o contexto.'


def _classify_delta(amount, reference):
    return 'matched' if amount == reference else 'different'


class Review:
    def __init__(self, query):
        self.query = query
        self.documents = []
        self.rows = []
        self.seen = set()
        self.clauses = defaultdict(lambda: defaultdict(list))
        self.statements = defaultdict(lambda: defaultdict(list))
        self.plans = {}
        self.bytes = self.pages = self.text_bytes = self.lines = 0

    def add(self, topic, title, note, source, *, level='info', other=None,
            amount=None, reference=None, day=None, period=None, calculation=None):
        row = dict(id=len(self.rows)+1, topic=topic, level=level, title=title, note=note, source=source)
        if other is not None:
            row['other'] = other
        if amount is not None:
            row['amount'] = money(amount)
        if reference is not None:
            row['reference'] = money(reference)
            row['delta'] = money(amount-reference)
        if day is not None:
            row['date'] = day
        if period is not None:
            row['period'] = period
        self.bytes += len(_canonical(row)) + 1
        if len(self.rows) >= MAX_ROWS or self.bytes > MAX_REPORT:
            raise ValueError('A análise excedeu 40.000 achados ou 24 MiB. Divida a seleção em grupos menores.')
        self.rows.append(row)
        if calculation is not None:
            self.plans[row['id']] = calculation

    def check(self, title, source, actual, expected, note, other=None, period=None, calculation=None):
        self.add('check', title, note, source, other=other, amount=actual, reference=expected,
                 level=_classify_delta(actual, expected), period=period, calculation=calculation)

    def read(self, file, ordinal):
        with _open_source(file) as source:
            doc, digest = source
            if digest in self.seen:
                raise ValueError('Há dois PDFs com conteúdo idêntico. Mantenha somente uma cópia de cada documento.')
            if not doc.is_pdf or doc.metadata.get('encryption') or not doc.permissions & fitz.PDF_PERM_COPY:
                raise ValueError('Use uma cópia PDF autorizada, legível e sem proteção para analisar o texto.')
            self.pages += len(doc)
            if self.pages > MAX_PAGES:
                raise ValueError('O conjunto excedeu 10.000 páginas. Analise uma seleção menor.')
            self.seen.add(digest)
            record = dict(id=ordinal, name=_clean(Path(file).name) or 'Documento', sha256=digest, pages=len(doc),
                          textPages=0)
            self.documents.append(record)
            first_row = len(self.rows)
            active_clause = None
            fallback = None
            for index, page in enumerate(doc):
                if page.first_annot is not None and any(a.type[0] == fitz.PDF_ANNOT_REDACT for a in page.annots()):
                    raise ValueError('Aplique as ocultações pendentes antes de analisar ou exportar o documento.')
                text = page.get_text('text', sort=True, flags=fitz.TEXTFLAGS_TEXT)
                self.text_bytes += len(text.encode('utf-8'))
                if self.text_bytes > MAX_TEXT:
                    raise ValueError('O texto extraído excedeu 16 MiB. Analise menos páginas por vez.')
                lines = []
                for match in re.finditer(r'[^\n\r]+', text):
                    candidate = _clean(match[0])
                    if not candidate:
                        continue
                    self.lines += 1
                    if self.lines > MAX_TOTAL_LINES:
                        raise ValueError('O texto extraído excedeu 150.000 linhas. Analise menos páginas por vez.')
                    if len(lines) >= 10_000 or len(candidate) > MAX_LINE:
                        raise ValueError('Uma página excedeu 10.000 linhas ou 4.096 caracteres por linha. Verifique a diagramação.')
                    lines.append(candidate)
                if lines:
                    record['textPages'] += 1
                    if fallback is None:
                        fallback = dict(document=ordinal, page=index+1, line=1, text=lines[0])
                    current = PageReview(self, ordinal, index + 1)
                    current.active_clause = active_clause
                    current.scan(lines)
                    active_clause = current.active_clause
                else:
                    self.add('coverage', 'Página sem texto pesquisável', 'Execute OCR e revise a página.',
                             dict(document=ordinal, page=index+1, line=0, text=''), level='review')
            self._summary(first_row, fallback)

    def _summary(self, offset, fallback):
        candidates = self.rows[offset:]
        ranking = {'check': 3, 'contract': 2, 'deadline': 2, 'statement': 2, 'ledger': 1, 'amount': 1}
        ranked = sorted((r for r in candidates if r['topic'] in ranking),
                        key=lambda r: (r['level'] == 'different', ranking[r['topic']]), reverse=True)
        if not ranked and fallback:
            self.add('summary', 'Trecho de abertura', 'Sem indicadores reconhecidos. Confira o texto e a cobertura das páginas.',
                     fallback, level='review')
        used = set()
        for row in ranked:
            src = row['source']
            key = (src['page'], src['line'])
            if key in used:
                continue
            used.add(key)
            self.add('summary', row['title'], row['note'], src, level=row['level'],
                     other=row.get('other'), period=row.get('period'),
                     amount=Decimal(row['amount']) if 'amount' in row else None,
                     reference=Decimal(row['reference']) if 'reference' in row else None,
                     day=row.get('date'))
            if len(used) >= 5:
                break

    def compare(self):
        if len(self.documents) < 2:
            return
        for ordinal in range(2, len(self.documents)+1):
            first, next_doc = self.clauses[1], self.clauses[ordinal]
            for key in sorted(first.keys() | next_doc.keys()):
                old, new = first.get(key), next_doc.get(key)
                if not old or not new:
                    self.add('comparison', key, f'Encontrada somente em um dos documentos 1 e {ordinal}. Confira a numeração e o OCR.',
                             (old or new)[0][0], level='review')
                    continue
                if len(old) != 1 or len(new) != 1:
                    self.add('comparison', key, 'Numeração repetida. Verifique a correspondência dos trechos.',
                             new[0][0], other=old[0][0], level='review')
                    continue
                changed = False
                for old_line, new_line in zip_longest(old[0], new[0]):
                    if old_line and new_line and old_line['text'] == new_line['text']:
                        continue
                    changed = True
                    self.add('comparison', key, _difference_note(old_line, new_line),
                             new_line or new[0][-1], other=old_line or old[0][-1], level='different')
                if not changed:
                    self.add('comparison', key, 'Texto extraído idêntico nesta seção. Confira as páginas sem texto pesquisável.',
                             new[0][0], other=old[0][0], level='matched')
            a, b = self.statements[1], self.statements[ordinal]
            pairs = [(key, key) for key in sorted(a.keys() & b.keys())]
            # Only compare different years when there is exactly one explicit
            # year per side. Never infer a year from a filename or OCR gap.
            for label in sorted({key[0] for key in a} & {key[0] for key in b}):
                left = [key for key in a if key[0] == label]
                right = [key for key in b if key[0] == label]
                if (len(left) == len(right) == 1 and left != right
                        and left[0][1].isdigit() and right[0][1].isdigit()):
                    pairs.append((left[0], right[0]))
            for before, after in pairs:
                old, new = a[before], b[after]
                label, period = after
                if before != after:
                    period = after[1] + ' × ' + before[1]
                if len(old) != 1 or len(new) != 1:
                    self.add('comparison', label, 'Indicador repetido no mesmo período ou coluna. Confira a seleção.',
                             new[0][0], other=old[0][0], period=period, level='review')
                    continue
                self.add('comparison', label, 'Valor do documento comparado menos a base. Confira unidade, moeda e período.',
                         new[0][0], other=old[0][0], level=_classify_delta(new[0][1], old[0][1]),
                         amount=new[0][1], reference=old[0][1], period=period,
                         calculation=Calculation('Entre documentos', 'reference', new[0][2],
                             Operand(old[0][0], old[0][1], label+' · '+before[1], old[0][2])))


class PageReview:
    """Arithmetic never crosses an unobserved row or a page boundary."""
    def __init__(self, review, ordinal, page):
        self.review, self.ordinal, self.page = review, ordinal, page
        self.periods, self.group = [], []
        self.metrics = defaultdict(list)
        self.bank = False
        self.balance = None
        self.active_clause = None

    def scan(self, lines):
        for number, line in enumerate(lines, start=1):
            source = dict(document=self.ordinal, page=self.page, line=number, text=line)
            normalized = fold(line)
            if self.review.query and fold(self.review.query) in normalized:
                self.review.add('search', 'Termo encontrado', 'Pesquisa literal sem distinção de caixa ou acentos.', source)
            self._legal(source, normalized)
            self._finance(source, normalized)
        self._reconcile()

    def _legal(self, src, normalized):
        hit = _clause(normalized)
        if hit:
            self.active_clause = []
            self.review.clauses[self.ordinal][hit].append(self.active_clause)
            self.review.add('contract', hit, 'Seção identificada pela numeração presente no texto.', src)
        if self.active_clause is not None:
            self.active_clause.append(src)
        if _OBLIGATIONS.search(normalized):
            self.review.add('contract', 'Obrigação ou condição a conferir',
                            'Trecho selecionado por expressão contratual. Leia a cláusula completa.', src, level='review')
        mentions = list(date_mentions(src['text']))
        for _, day in mentions:
            self.review.add('deadline', 'Data' if day else 'Data inválida',
                            'Confira se a data representa um prazo.' if day else 'Data inexistente no calendário. Revise a origem.',
                            src, level='info' if day else 'review', day=day)
        if _DEADLINE.search(normalized):
            self.review.add('deadline', 'Possível prazo', 'Confirme o evento inicial e a contagem em dias úteis ou corridos.',
                            src, level='review')
        personal = [name for name, pattern in _PERSONAL.items() if pattern.search(normalized)]
        if personal:
            self.review.add('sensitive', ' · '.join(personal),
                            'Indício pelo formato do texto. O relatório inclui a informação original.', src, level='review')

    def _finance(self, src, normalized):
        line = src['text']
        header = _periods(normalized)
        if header:
            self.periods = header
            self.group = []
            return
        equation = equation_parts(line)
        if equation:
            currency, left, right = equation.currencies
            self.review.check('Equação impressa', src, equation.actual, equation.expected,
                              'Expressão de dois termos. Resultado calculado com arredondamento ao centavo.',
                              calculation=Calculation('Equação impressa', equation.operation, currency,
                                  Operand(src, equation.left, 'Primeiro termo', left),
                                  Operand(src, equation.right, 'Segundo termo', right)))
            self.group = []
            return
        metric = _metric(normalized)
        values = amounts(line, integers=bool(metric))
        if len(values) > 48:
            raise ValueError('Uma linha contém mais de 48 valores. Separe o demonstrativo por colunas.')
        for amount in values:
            if amount.currency or amount.decimal:
                self.review.add('amount', 'Valor monetário' if amount.currency else 'Número decimal',
                                'Padrão brasileiro. Confira a unidade no documento.', src, amount=amount.value)
            phrase = written_after(line, amount.end)
            if phrase:
                stated = written_amount(phrase)
                if stated is None:
                    self.review.add('check', 'Valor por extenso', 'Não foi possível interpretar a grafia com segurança.',
                                    src, amount=amount.value, level='review')
                else:
                    self.review.check('Valor por extenso', src, amount.value, stated,
                                      'Algarismos em comparação com a expressão entre parênteses.',
                                      calculation=Calculation('Por extenso', 'reference', amount.currency,
                                          Operand(src, stated, 'Por extenso · '+phrase, True)))
        if metric and values:
            self._statement(metric, src, values)
            self.group = []
            return
        if _ACCOUNT.match(normalized) or _OPENING.search(normalized):
            self.bank = True
        if (_ENTRY_DATE.match(normalized) and values and
                (values[0].marked or _DEBIT.search(normalized) or _CREDIT.search(normalized))):
            self.bank = True
        if self.bank:
            self._ledger(src, normalized, values)
            self.group = []
            return
        if _TOTAL.match(normalized):
            if len(values) == 1 and len(self.group) >= 2:
                expected = sum(amount for _, amount in self.group)
                self.review.check('Soma das linhas', src, values[0].value, expected,
                                  f'Hipótese de soma das linhas {self.group[0][0]["line"]} a {self.group[-1][0]["line"]}. Confira a composição.',
                                  other=self.group[0][0])
            self.group = []
        elif len(values) == 1 and values[0].end == len(line) and re.search(r'[a-z]', normalized) and not _ENTRY_DATE.match(normalized):
            self.group.append((src, values[0].value))
        else:
            self.group = []

    def _statement(self, label, src, values):
        if len(values) > 12 or (self.periods and (len(values) != len(self.periods)
                                                  or len(set(self.periods)) != len(self.periods))):
            self.review.add('statement', label, 'Colunas incompatíveis com o cabeçalho. Revise o alinhamento.', src, level='review')
            return
        previous = None
        for i, amount in enumerate(values):
            period = self.periods[i] if self.periods else f'Coluna {i+1}'
            self.metrics[label, period].append((src, amount.value, amount.currency))
            self.review.statements[self.ordinal][label, period].append((src, amount.value, amount.currency))
            self.review.add('statement', label, 'Valor na unidade apresentada pelo demonstrativo.', src,
                            amount=amount.value, period=period)
            if previous is not None:
                self.review.add('comparison', label, 'Coluna da direita menos a imediatamente anterior. Confira a ordem dos períodos.',
                                src, period=period, amount=amount.value, reference=previous.value,
                                calculation=Calculation('Entre colunas', 'reference', amount.currency, previous))
            previous = Operand(src, amount.value, label+' · '+period, amount.currency)

    def _reconcile(self):
        checks = [
            ('Lucro bruto', 'Receita líquida', 'Custo das vendas', True),
            ('Ativo total', 'Ativo circulante', 'Ativo não circulante', False),
            ('Ativo total', 'Passivo exigível', 'Patrimônio líquido', False),
            ('Passivo exigível', 'Passivo circulante', 'Passivo não circulante', False),
        ]
        for total, left, right, deduct in checks:
            for metric, period in sorted(self.metrics):
                if metric != total:
                    continue
                parts = [self.metrics.get((label, period), []) for label in (total, left, right)]
                if any(len(items) != 1 for items in parts):
                    continue
                (src, actual, currency), (a, x, cx), (b, y, cy) = [items[0] for items in parts]
                sign = '−' if deduct else '+'
                expected = x-abs(y) if deduct else x+y
                note = (f'{left} (linha {a["line"]}) {sign} ' + ('módulo de ' if deduct else '') +
                        f'{right.lower()} (linha {b["line"]}). Confirme o sinal e a unidade.')
                self.review.check(total, src, actual, expected, note, other=a, period=period,
                                  calculation=Calculation('Demonstrativo', 'deduct' if deduct else 'add', currency,
                                      Operand(a, x, left, cx), Operand(b, y, right, cy)))

    def _ledger(self, src, text, values):
        if not values:
            if _ENTRY_DATE.match(text):
                self.balance = None
            return
        if _OPENING.search(text):
            self.balance = (src, values[0].value, values[0].currency) if len(values) == 1 else None
            self.review.add('ledger', 'Saldo de abertura', 'Referência para a conferência dos lançamentos seguintes.',
                            src, amount=self.balance[1] if self.balance else None, level='info' if self.balance else 'review')
            return
        if _CLOSING.search(text) and len(values) == 1:
            if self.balance is not None:
                previous, value, currency = self.balance
                plan = None if currency is None else Calculation('Saldo anterior', 'reference', values[0].currency,
                    Operand(previous, value, 'Saldo informado', currency))
                self.review.check('Saldo de encerramento', src, values[0].value, value,
                                  'Conferência com o saldo calculado ou informado anteriormente.', other=previous,
                                  calculation=plan)
            self.balance = (src, values[0].value, values[0].currency)
            self.review.add('ledger', 'Saldo de encerramento', 'Saldo transcrito do extrato.', src, amount=values[0].value)
            return
        if not _ENTRY_DATE.match(text) or len(values) > 2:
            self.balance = None
            self.review.add('ledger', 'Lançamento ambíguo', 'Cálculo interrompido. Confira a data e as colunas do extrato.',
                            src, level='review')
            return
        value = values[0]
        debit, credit = bool(_DEBIT.search(text)), bool(_CREDIT.search(text))
        if value.marked and (debit and value.value > 0 or credit and value.value < 0):
            self.balance = None
            self.review.add('ledger', 'Sinal divergente',
                            'A indicação de débito ou crédito diverge da descrição. Confira o sentido e o saldo.',
                            src, amount=value.value, level='review')
            return
        if not value.marked and debit == credit:
            self.balance = None
            self.review.add('ledger', 'Sentido não identificado', 'Não há indicação segura de entrada ou saída.',
                            src, amount=value.value, level='review')
            return
        signed = value.value if value.marked or credit else -value.value
        day = next((iso for token, iso in date_mentions(text) if text.startswith(token)), None)
        self.review.add('ledger', 'Lançamento', 'Sinal lido do valor.' if value.marked else
                        'Sinal inferido pela descrição. Confirme o sentido da operação.', src,
                        level='info' if value.marked else 'review', amount=signed, day=day)
        expected = self.balance[1] + signed if self.balance else None
        if len(values) == 2:
            balance = values[1].value
            if expected is not None:
                previous, before, currency = self.balance
                plan = None
                if value.marked and currency is not None:
                    plan = Calculation('Lançamento', 'add', values[1].currency,
                                       Operand(previous, before, 'Saldo informado', currency),
                                       Operand(src, signed, 'Lançamento com sinal', value.currency))
                self.review.check('Saldo após lançamento', src, balance, expected,
                                  'Saldo anterior mais o lançamento com sinal. Confira a ordem das linhas.', other=previous,
                                  calculation=plan)
            self.balance = (src, balance, values[1].currency)
        else:
            # None distinguishes a derived balance from an actual bank entry.
            self.balance = (src, expected, None) if expected is not None else None


@contextmanager
def _open_source(file):
    doc, digest = _source(file, {})
    with doc:
        yield doc, digest


def analyze(inputs, output, options):
    if not 1 <= len(inputs) <= MAX_DOCS:
        raise ValueError('Selecione de 1 a 25 PDFs locais.')
    if set(options) - {'format', 'query', 'receipt'}:
        raise ValueError('Opção desconhecida para a análise de documentos.')
    query = options.get('query', '')
    if not isinstance(query, str) or len(query.encode('utf-8')) > 320:
        raise ValueError('A pesquisa aceita até 320 bytes de texto.')
    mode = options.get('format', 'json')
    if mode not in ('json', 'xlsx', 'xlsx-dynamic'):
        raise ValueError('Escolha o formato JSON ou Excel.')
    review = Review(_clean(query))
    for ordinal, file in enumerate(inputs, 1):
        review.read(file, ordinal)
    review.compare()
    report = dict(schema=1, review_required=True, query=review.query, documents=review.documents, rows=review.rows)
    report['receipt'] = hashlib.sha256(_canonical(report)).hexdigest()
    data = _canonical(report)
    if len(data) > MAX_REPORT:
        raise ValueError('O relatório excedeu 24 MiB. Analise uma seleção menor.')
    if mode in ('xlsx', 'xlsx-dynamic'):
        if options.get('receipt') != report['receipt']:
            raise ValueError('A análise mudou ou não foi conferida. Analise novamente os mesmos PDFs antes de exportar.')
        _export(report, output, review.plans if mode == 'xlsx-dynamic' else None)
    else:
        _private_write(output, data)


def _export(report, output, plans=None):
    """The default contains no formulas. Only application-generated plans opt in."""
    import xlsxwriter
    from zipfile import ZipFile

    path = Path(output)
    settings = {'constant_memory': True, 'tmpdir': str(path.parent), 'strings_to_numbers': False,
                'strings_to_formulas': False, 'strings_to_urls': False}
    with path.open('xb') as stream:
        os.fchmod(stream.fileno(), 0o600)
        with xlsxwriter.Workbook(stream, settings) as workbook:
            workbook.set_properties({'title': 'Análise documental', 'author': 'PDF'})
            title = workbook.add_format({'bold': True, 'font_color': 'white', 'bg_color': '#15314B',
                                         'valign': 'vcenter'})
            heading = workbook.add_format({'bold': True, 'font_color': 'white', 'bg_color': '#00685E',
                                           'valign': 'vcenter', 'text_wrap': True})
            copy = workbook.add_format({'valign': 'top', 'text_wrap': True})
            monospaced = workbook.add_format({'font_name': 'Courier New', 'font_size': 10, 'valign': 'top'})
            notes = workbook.add_format({'valign': 'vcenter', 'text_wrap': True, 'bg_color': '#EAF6F4'})
            money_fmt = workbook.add_format({'num_format': '#,##0.00;[Red](#,##0.00);0.00', 'valign': 'top'})
            attention = workbook.add_format({'bold': True, 'font_color': '#994004', 'bg_color': '#FFF0C8',
                                             'text_wrap': True, 'valign': 'top'})
            difference = workbook.add_format({'bold': True, 'font_color': '#A11116', 'bg_color': '#FFE5E5',
                                              'text_wrap': True, 'valign': 'top'})

            def literal(sheet, row, col, value, style=copy):
                text = str(value)
                # In constant-memory mode XlsxWriter treats this exact wrapper
                # as rich XML even for write_string(). Keep it literal.
                if text.startswith('<r>') and text.endswith('</r>'):
                    text = "'" + text
                if sheet.write_string(row, col, text, style) != 0:
                    raise ValueError('Uma célula excedeu o limite da planilha.')

            def numeric(sheet, row, col, value):
                if value is not None:
                    # Excel rounds beyond fifteen significant digits. Preserve
                    # the exact source cents as literal text above this limit.
                    if len(Decimal(value).as_tuple().digits) > 15:
                        literal(sheet, row, col, value, monospaced)
                    elif sheet.write_number(row, col, float(value), money_fmt) != 0:
                        raise ValueError('Não foi possível gravar o valor na planilha.')

            def table(sheet, row, fields, widths, frozen):
                sheet.set_row(row, 34)
                for col, (field, width) in enumerate(zip(fields, widths)):
                    sheet.set_column(col, col, width)
                    literal(sheet, row, col, field, heading)
                sheet.freeze_panes(row+1, frozen)
                sheet.hide_gridlines(2)
                sheet.set_landscape()
                sheet.fit_to_pages(1, 0)
                sheet.repeat_rows(row)

            def banner(sheet, i, end, text, fmt):
                sheet.set_row(i, 30)
                # merge_range accepts formula-like input through write(). Only
                # merge a blank area, then use write_string explicitly.
                sheet.merge_range(i, 0, i, end, '', fmt)
                literal(sheet, i, 0, text, fmt)

            cover = workbook.add_worksheet('Fontes')
            banner(cover, 0, 4, 'Análise financeira e jurídica  |  PDF', title)
            lines = [
                'Conferência local por regras. Confirme cada achado no original antes de tomar decisões.',
                'O texto extraído pode conter dados pessoais, erros de OCR e conteúdo invisível. Proteja esta planilha.',
                'As linhas são as do texto extraído por página, com espaços normalizados. O documento 1 é a base da comparação.',
                'Diferença = valor menos referência. A análise não converte moedas, unidades ou períodos. Valores extensos são preservados como texto.',
                'Resumo com até cinco trechos por arquivo. A pesquisa e a comparação dependem de uma camada de texto legível.',
                'Pesquisa local — ' + (report['query'] or 'sem termo adicional'),
                'Conferência da prévia — ' + report['receipt'],
            ]
            for index, text in enumerate(lines, 1):
                banner(cover, index, 4, text, notes if index%2 else copy)
            base = len(lines) + 1
            table(cover, base, ['Nº', 'Documento', 'Páginas', 'Com texto', 'SHA-256 do PDF'], [8, 40, 11, 12, 72], 1)
            for doc in report['documents']:
                row = base + doc['id']
                cover.set_row(row, 32)
                cover.write_number(row, 0, doc['id'])
                literal(cover, row, 1, doc['name'])
                cover.write_number(row, 2, doc['pages'])
                cover.write_number(row, 3, doc['textPages'])
                literal(cover, row, 4, doc['sha256'], monospaced)
            cover.autofilter(base, 0, base+len(report['documents']), 4)
            if plans is not None:
                dynamic_rows = write_sheet(workbook, report, plans, literal=literal, table=table, banner=banner,
                                           styles=(title, notes, copy, attention, monospaced))
            fields = ['Estado', 'Indicador', 'Data ou período', 'Valor', 'Referência', 'Diferença',
                      'Nº PDF', 'Página', 'Linha', 'Trecho do documento', 'Observação',
                      'Outro PDF', 'Página de referência', 'Linha de referência', 'Trecho de referência']
            widths = [19, 29, 19, 21, 21, 21, 9, 10, 9, 62, 50, 11, 14, 14, 62]
            for topic, name in TOPICS.items():
                selected = [item for item in report['rows'] if item['topic'] == topic]
                if not selected:
                    continue
                sheet = workbook.add_worksheet(name)
                table(sheet, 0, fields, widths, 2)
                sheet.autofilter(0, 0, len(selected), len(fields)-1)
                for i, item in enumerate(selected, 1):
                    sheet.set_row(i, 54)
                    level = item['level']
                    literal(sheet, i, 0, LEVELS[level], {'review': attention, 'different': difference}.get(level, copy))
                    literal(sheet, i, 1, item['title'])
                    literal(sheet, i, 2, item.get('period') or item.get('date', ''))
                    for j, field in enumerate(('amount', 'reference', 'delta'), 3):
                        numeric(sheet, i, j, item.get(field))
                    literal(sheet, i, 10, item['note'])
                    for key, j in [('source', 6), ('other', 11)]:
                        if key in item:
                            point = item[key]
                            sheet.write_number(i, j, point['document'])
                            sheet.write_number(i, j+1, point['page'])
                            if point['line']:
                                sheet.write_number(i, j+2, point['line'])
                            literal(sheet, i, j+3, point['text'])
    with ZipFile(path) as archive:
        if archive.testzip() is not None or 'xl/workbook.xml' not in archive.namelist():
            raise ValueError('A verificação final da planilha falhou.')
        if plans is not None:
            verify_sheet(archive, dynamic_rows, plans)
