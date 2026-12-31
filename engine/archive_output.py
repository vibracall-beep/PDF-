"""Shared checks before OCR or archival results leave the private job directory."""
from __future__ import annotations
from pathlib import Path
import hashlib
import re
import shutil
import tempfile
import unicodedata


def _terms(text):
    # Ignore discretionary hyphenation, space widths and line wrapping.
    return set(re.findall(r'[^\W_]{3,}', unicodedata.normalize('NFKC', text).casefold()))


def check_text_and_pages(before, after):
    if not after.is_pdf or after.is_repaired or not len(before) or len(after) != len(before):
        raise ValueError('A conversão gerou um PDF inválido ou alterou o total de páginas.')
    for index in range(len(before)):
        old, new = before[index], after[index]
        if max(abs(old.rect.width - new.rect.width), abs(old.rect.height - new.rect.height)) > 1:
            raise ValueError(f'A conversão alterou as dimensões da página {index + 1}.')
        source, target = old.get_text(), new.get_text()
        # In particular, some combinations of a PDF writer and OCR renderer
        # translate a two-byte invisible font to a single-byte encoding.
        if any(target.count(char) > source.count(char) for char in ('\x00', '\ufffd')):
            raise ValueError(f'A camada de texto da página {index + 1} contém caracteres inválidos. '
                             'A cópia foi recusada para preservar a pesquisa e a seleção de texto.')
        if source.strip() and not target.strip():
            raise ValueError(f'O texto original da página {index + 1} desapareceu durante a conversão.')
        if _terms(source) - _terms(target):
            raise ValueError(f'A conversão perdeu termos pesquisáveis na página {index + 1}.')


def convert(operation, input_path, output, options, password, *, execute):
    from pdf_engine import open_pdf, save, _encrypted_output
    from pdf_standards import validate_pdf
    from resource_budget import worker_count
    import fitz
    profile = options.get('archive_profile','2b')
    archive = operation == 'pdfa'
    if archive and profile not in ('1b','2b','3b'):
        raise ValueError('Escolha PDF/A-1b, PDF/A-2b ou PDF/A-3b.')
    language = options.get('language', 'por+eng')
    if not isinstance(language, str) or not re.fullmatch(r'[A-Za-z0-9_]{2,24}(?:\+[A-Za-z0-9_]{2,24}){0,7}',language):
        raise ValueError('Idioma inválido. Selecione um ou mais idiomas de OCR instalados.')
    with tempfile.TemporaryDirectory(prefix='pdf-archive-') as tmp:
        root = Path(tmp)
        original = root / 'original.pdf'
        # A single snapshot for inspection, external processing and comparison.
        shutil.copyfile(input_path, original)
        with open_pdf(original, password) as doc:
            protection = _encrypted_output(doc, password)
            if protection and archive:
                raise ValueError('PDF/A não permite criptografia. Desbloqueie uma cópia explicitamente antes de converter.')
            source = original
            if protection:
                source = root / 'source.pdf'
                save(doc, source, encryption=fitz.PDF_ENCRYPT_NONE)
            generated = root / 'result.pdf'
            kind = 'pdfa-' + profile[0] if archive else 'pdf'
            execute(['ocrmypdf','--jobs',str(worker_count()),'--output-type',kind,
                     '--skip-text','--language',language,source,generated],timeout=1800)
            with open_pdf(generated) as result:
                check_text_and_pages(doc, result)
                if protection:
                    save(result, output, **protection)
                else:
                    shutil.copyfile(generated, output)
        if archive:
            # The exact bytes still in the unpublished, private staging area.
            report = validate_pdf(output, root/'report.json', {'flavour':profile}, standard='pdfa')
            with Path(output).open('rb') as handle:
                digest = hashlib.file_digest(handle,'sha256').hexdigest()
            if (report.get('compliant') is not True or report.get('flavour') != profile
                    or report.get('standard') != 'pdfa' or report.get('input_sha256') != digest):
                raise ValueError(f'O veraPDF não confirmou a conformidade PDF/A-{profile} desta cópia. '
                                 'A saída foi recusada e o original foi preservado.')
