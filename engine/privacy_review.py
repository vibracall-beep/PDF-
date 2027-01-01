"""Local, text-layer suggestions; review individual occurrences before redaction.

Only the source fingerprint, categories and positions leave this process.
The presentation client draws the page in memory from those exact source
bytes. It sends back only approved IDs, never trusted client rectangles.
"""
from __future__ import annotations

import math
import re

import fitz

from pdf_content import _digest, _json, _overlap, _source

MAX_MATCHES = 5000
MAX_TEXT = 8 * 1024 * 1024
MAX_PAGES = 10000
# These are shape matches, not assertions of Brazilian registration validity.
# Keep malformed check digits visible for human review, including OCR errors.
_CNPJ = r'(?:[A-Z0-9]{2}\.[A-Z0-9]{3}\.[A-Z0-9]{3}/[A-Z0-9]{4}-?\d{2}|[A-Z0-9]{12}-?\d{2})'
_CPF = r'(?:\d{3}\.?\d{3}\.?\d{3}-?\d{2})'
_PREFIX = r'\s*(?:n[º°o.]{0,4}\s*)?(?:[:#\-]\s*)?'
_PATTERNS = [
    ('email', r"(?<![\w.+%-])([\w!#$%&'*+/=?^{}|~.-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8})(?![\w-])"),
    ('cpf', r'\bCPF' + _PREFIX + '(' + _CPF + r')(?!\d)'),
    ('cnh', r'\bCNH' + _PREFIX + r'(\d{11})(?!\d)'),
    ('rg', r'\bRG' + _PREFIX + r'((?:[A-Z]{2}[- ]?)?(?:\d{1,3}\.\d{3}\.\d{3}|\d{6,10})(?:-[\dX])?)(?![\w])'),
    ('pis', r'\b(?:PIS|NIS|PASEP)' + _PREFIX + r'(\d{3}\.?\d{5}\.?\d{2}-?\d)(?!\d)'),
    ('passport', r'\bpassaporte' + _PREFIX + r'([A-Z]{2}\s?\d{6})(?!\w)'),
    ('cnpj', r'(?<!\w)(' + _CNPJ + r')(?!\w)'),
    ('phone', r'\b(?:tel(?:efone)?\.?|cel(?:ular)?\.?|WhatsApp|fone)' + _PREFIX +
     r'((?:\+?55\s*)?(?:(?:\(\d{2}\)|\d{2})\s*)?9?\d{4}[-. ]?\d{4})(?!\d)'),
    ('phone', r'(?<![\w+])((?:\+?55[\s.-]*)?(?:\(\s*\d{2}\s*\)[\s.-]*|\d{2}[\s.-]+)9?\d{4}[-. ]?\d{4})(?!\d)'),
    ('phone', r'(?<![\w+])(\+?55\d{2}9?\d{4}[-. ]?\d{4})(?!\d)'),
    ('phone', r'(?<!\w)([1-9]\d9?\d{4}[-. ]\d{4})(?!\w)'),
    ('cpf_phone', r'(?<!\w)([1-9]\d9\d{8})(?!\w)'),
    ('cpf', r'(?<!\w)(' + _CPF + r')(?!\w)'),
    ('phone', r'(?<!\w)([1-9]\d[2-5]\d{7})(?!\w)'),
]
MATCHERS = [(kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in _PATTERNS]


def _matches(text):
    """One suggestion per span. Never expose the matched value in reports."""
    occupied = bytearray(len(text))
    found = []
    for kind, regex in MATCHERS:
        for match in regex.finditer(text):
            start, end = match.span(1)
            if any(occupied[start:end]):
                continue
            occupied[start:end] = b'\x01' * (end-start)
            found.append((start, end, kind))
            if len(found) > MAX_MATCHES:
                raise ValueError('Há muitas ocorrências. Selecione menos páginas.')
    return sorted(found)


def _page_candidates(page, budget):
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    blocks = page.get_text('rawdict', flags=flags)['blocks']
    limits = page.rect * page.derotation_matrix
    found, seen = [], set()
    have_text = False
    for block in blocks:
        if block['type'] != 0:
            continue
        for line in block['lines']:
            chars = [ch for span in line['spans'] for ch in span['chars'] if ch.get('c')]
            text = ''.join(ch['c'] for ch in chars)
            budget -= len(text.encode('utf-8'))
            if budget < 0:
                raise ValueError('A revisão excede 8 MiB de texto. Selecione menos páginas.')
            if not text.strip():
                continue
            have_text = True
            matches = _matches(text)
            if not matches:
                continue
            if len(chars) != len(text):
                chars = [ch for ch in chars for _ in ch['c']]
            for start, end, kind in matches:
                bounds = fitz.Rect()
                for glyph in chars[start:end]:
                    bounds |= fitz.Rect(glyph['bbox'])
                if (bounds.is_infinite or bounds.is_empty or not all(map(math.isfinite, bounds))
                        or not limits.contains(bounds)):
                    raise ValueError('Uma ocorrência ultrapassa a página. Confira a área manualmente.')
                key = tuple(bounds)
                if key not in seen:
                    found.append((kind, bounds))
                    seen.add(key)
                    if len(found) > MAX_MATCHES:
                        raise ValueError('Há muitas ocorrências. Selecione menos páginas.')
    return found, have_text, budget


def _inspect(doc, digest, scope):
    items, positions, empty = [], {}, []
    budget = MAX_TEXT
    if len(scope) > MAX_PAGES:
        raise ValueError('Selecione no máximo 10 mil páginas para a revisão.')
    for index in scope:
        page = doc[index]
        found, has_text, budget = _page_candidates(page, budget)
        if not has_text:
            empty.append(index+1)
        if len(items) + len(found) > MAX_MATCHES:
            raise ValueError('Há mais de 5 mil sugestões. Selecione menos páginas.')
        for number, (kind, rect) in enumerate(found, 1):
            # The engine uses unrotated PDF points. The UI uses a top-left
            # normalized overlay on the displayed (possibly rotated) crop box.
            rotated = rect * page.rotation_matrix
            region = [(rotated.x0-page.rect.x0)/page.rect.width,
                      (rotated.y0-page.rect.y0)/page.rect.height,
                      (rotated.x1-page.rect.x0)/page.rect.width,
                      (rotated.y1-page.rect.y0)/page.rect.height]
            if not all(math.isfinite(x) and -0.00001 <= x <= 1.00001 for x in region):
                raise ValueError('Não foi possível localizar uma ocorrência na página.')
            normalized = [min(1.0, max(0.0, x)) for x in region]
            ident = f'p{index+1}-r{number}'
            positions[ident] = (index, list(rect))
            items.append(dict(id=ident, page=index+1, kind=kind, region=normalized))
    report = dict(version=1, source_sha256=digest, pages=[i+1 for i in scope],
                  without_text=empty, suggestions=items)
    report['plan_sha256'] = _digest([report, positions])
    return report, positions


def _approved(report, positions, selection):
    if (not isinstance(selection, dict)
            or set(selection) != {'source_sha256', 'plan_sha256', 'approved', 'ids'}
            or selection.get('approved') is not True):
        raise ValueError('Aprove explicitamente as ocorrências antes de criar a cópia.')
    if selection['source_sha256'] != report['source_sha256'] or selection['plan_sha256'] != report['plan_sha256']:
        raise ValueError('A origem, as páginas ou os dados da revisão mudaram. Refaça a análise.')
    ids = selection['ids']
    if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_MATCHES
            or any(not isinstance(i, str) or i not in positions for i in ids) or len(ids) != len(set(ids))):
        raise ValueError('Escolha ocorrências distintas da análise atual.')
    chosen = set(ids)
    grouped = {}
    for ident, (page, rect) in positions.items():
        if ident in chosen:
            grouped.setdefault(page, []).append(rect)
    for ident, (page, rect) in positions.items():
        if ident not in chosen and page in grouped:
            # Reject intersecting suggestions without thousands of needless
            # object allocations for distant regions on a dense page.
            if any(other[1] < rect[3] and rect[1] < other[3]
                   and other[0] < rect[2] and rect[0] < other[2]
                   and _overlap(other, rect) for other in grouped[page]):
                raise ValueError('Duas ocorrências se sobrepõem. Revise as duas áreas antes de continuar.')
    return grouped


def process(operation, path, output, options):
    import pdf_engine as engine
    from pdf_content import _save
    from pdf_redaction import verify_saved
    applying = operation == 'redact'
    allowed = {'pages', 'password'}
    if applying:
        allowed.add('privacy_selection')
    if set(options) - allowed:
        raise ValueError('A revisão automática não pode ser combinada com texto ou áreas manuais.')
    doc, digest = _source(path, options)
    try:
        engine._separate_page_aliases(doc)
        pages = engine.parse_pages(options.get('pages'), len(doc))
        report, positions = _inspect(doc, digest, pages)
        if not applying:
            _json(output, report)
            return
        selected = _approved(report, positions, options.get('privacy_selection'))
        audit = engine._modify(doc, list(selected), 'redact', {}, reviewed_rects=selected)
        _save(doc, output)
        verify_saved(output, options.get('password', ''), audit)
    finally:
        doc.close()
