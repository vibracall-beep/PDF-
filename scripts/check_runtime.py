#!/usr/bin/env python3
"""Exercise the portable engines using only a synthetic fixture; no user files."""
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile


def check_qpdf_crypto(directory, source, executable):
    """Exercise password authentication and AES output through private job stdin."""
    import fitz
    from owned_process import OwnedProcess
    from runtime_lease import inherited_fds

    reader = 'portable-synthetic-reader'
    owner = 'portable-synthetic-owner'
    wrong = 'portable-synthetic-incorrect'
    expected_text = 'PDF portable verification'

    def job(options, expected=0):
        # No password in argv, environment, a retained job file or diagnostics.
        # A regular anonymous descriptor matches the native serialization path.
        with tempfile.TemporaryFile(mode='w+b', dir=directory) as request:
            request.write(json.dumps(options).encode()); request.flush(); request.seek(0)
            child = OwnedProcess([str(executable), '--job-json-file=/dev/stdin'],
                                 stdin=request, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 pass_fds=inherited_fds())
            stdout, stderr = child.communicate(30, output_limit=65536)
        if child.returncode != expected or not child.cleanup_confirmed:
            raise RuntimeError('Private qpdf crypto verification failed (status '
                               + str(child.returncode) + ').')
        if expected == 2 and b'invalid password' not in stderr.lower():
            raise RuntimeError('qpdf did not reject the incorrect synthetic password as expected.')
        return stdout

    def inspect(path, bits, revision, version, cipher):
        options = {'inputFile': str(path), 'password': reader}
        job(dict(options, check=''))
        job(dict(options, password=wrong, check=''), expected=2)
        data = job(dict(options, json='2', jsonKey=['encrypt']))
        receipt = json.loads(data)
        encrypted = receipt.get('encrypt', {})
        parameters = encrypted.get('parameters', {})
        if (type(receipt.get('version')) is not int or receipt['version'] != 2
                or encrypted.get('encrypted') is not True
                or encrypted.get('userpasswordmatched') is not True
                or encrypted.get('ownerpasswordmatched') is not False
                or any(type(parameters.get(key)) is not int or parameters[key] != value
                       for key, value in (('bits', bits), ('R', revision), ('V', version)))
                or any(parameters.get(key) != cipher
                       for key in ('method', 'streammethod', 'stringmethod', 'filemethod'))):
            raise RuntimeError('qpdf did not report the required cipher and password roles.')
        with fitz.open(path) as document:
            if (not document.needs_pass or document.authenticate('') != 0
                    or document.authenticate(wrong) != 0 or document.authenticate(reader) == 0
                    or document.page_count != 1 or expected_text not in document[0].get_text()):
                raise RuntimeError('Independent encrypted PDF reopening or text verification failed.')

    protected = directory / 'qpdf-aes128.pdf'
    upgraded = directory / 'qpdf-aes256.pdf'
    if os.path.lexists(protected) or os.path.lexists(upgraded):
        raise RuntimeError('Synthetic qpdf verification refuses an occupied output.')
    with fitz.open(source) as document:
        document.save(protected, encryption=fitz.PDF_ENCRYPT_AES_128,
                      user_pw=reader, owner_pw=owner)
    protected.chmod(0o600)
    inspect(protected, 128, 4, 4, 'AESv2')
    # Upgrade the actual protected input, so both legacy authentication and
    # modern encryption must work in the same isolated qpdf process.
    job({'inputFile': str(protected), 'password': reader, 'outputFile': str(upgraded),
         'encrypt': {'userPassword': reader, 'ownerPassword': owner, '256bit': {}}})
    upgraded.chmod(0o600)
    inspect(upgraded, 256, 6, 5, 'AESv3')
    return {'aes128Authenticated': True, 'aes256Verified': True,
            'incorrectPasswordsRejected': True, 'independentTextVerified': True}


def check_document_copies(root,source):
    import hashlib
    import fitz
    from pdf_engine import run
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    blank=root/'blank.pdf'
    run('blank',[],blank,{'paper':'a4','landscape':True,'count':2})
    with fitz.open(blank) as pdf:
        if len(pdf)!=2 or pdf[0].rect.width<=pdf[0].rect.height:
            raise RuntimeError('Unexpected blank page geometry in the private runtime.')
    output=root/'private-properties.json'
    run('properties-inspect',[source],output,{})
    state=json.loads(output.read_text())
    if state['source_sha256']!=before: raise RuntimeError('Review does not describe the selected input.')
    fields=dict(state['fields'],title='Verificação local')
    run('properties-edit',[source],root/'properties.pdf',dict(source_sha256=before,fields=fields))
    run('visual-copy',[source],root/'visual.pdf',dict(source_sha256=before,confirm_visual_export=True,dpi=120))
    with fitz.open(root/'properties.pdf') as updated,fitz.open(root/'visual.pdf') as flat,fitz.open(source) as pdf:
        if updated.metadata['title']!=fields['title'] or updated[0].get_text()!=pdf[0].get_text():
            raise RuntimeError('Metadata editing changed the original text.')
        image=flat[0].get_images()
        if len(image)!=1 or flat[0].get_text() or flat[0].get_links() or flat.embfile_count():
            raise RuntimeError('Unexpected objects in visual copy.')
        if fitz.Pixmap(flat,image[0][0]).samples!=pdf[0].get_pixmap(dpi=120).samples:
            raise RuntimeError('Visual copy changed the rendered page.')
    if hashlib.sha256(source.read_bytes()).hexdigest()!=before:
        raise RuntimeError('Original was changed by a copy operation.')
    print('Portable document tools: blank pages, inspection, properties and exact visible pixels passed.',flush=True)


def check_review_tools(root):
    """Exercise the delivered review tools on a fresh PDF in each installation."""
    from pdf_engine import run
    import fitz
    import zipfile
    editing = root / 'edit.pdf'
    with fitz.open() as doc:
        for number in (1,2,3):
            page = doc.new_page()
            page.insert_text((50,75), f'Version ABC page {number}', fontsize=12)
            page.insert_text((50,200), 'Keep this paragraph.')
            page.add_text_annot((330,350), 'Retain')
        doc.save(editing)
    inspection = root / 'content.json'
    run('content-inspect',[editing],inspection)
    state = json.loads(inspection.read_bytes())
    changes = [dict(id=item['id'],action='replace',rect=item['rect'],text=item['text'].replace('ABC','XY'),
                    font_size=item['font_size'],alignment='left',color=item['color'],character_spacing=0.0,
                    allow_font_substitution=False)
               for item in state['objects'] if item['kind'] == 'text' and 'ABC' in item['text'] and item['page'] in (1,3)]
    output = root / 'edited.pdf'
    run('content-apply',[editing],output,dict(source_sha256=state['source_sha256'],edits=changes))
    with fitz.open(output) as doc:
        if doc.page_count != 3 or len(changes) != 2:
            raise ValueError('Incomplete multi-page edit.')
        for page,word in zip(doc,['XY','ABC','XY']):
            if word not in page.get_text() or 'Keep this paragraph.' not in page.get_text() or not list(page.annots()):
                raise ValueError('Incorrect multi-page edit or lost annotation.')
    source = root / 'contract.pdf'
    address = 'test@example.invalid'
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 52), 'CLÁUSULA PRIMEIRA - Pagamento')
        page.insert_text((50, 100), 'Valor devido R$ 512,45 em 12/09/2026.')
        page.insert_text((50, 150), address)
        page.set_rotation(90)
        doc.save(source)
    original = source.read_bytes()
    review, report = root / 'private.json', root / 'values.json'
    run('privacy-review', [source], review)
    plan = json.loads(review.read_bytes())
    found = [item['id'] for item in plan['suggestions'] if item['kind'] == 'email']
    if len(found) != 1 or address.encode() in review.read_bytes():
        raise ValueError('The installed privacy module produced an invalid review.')
    selection = dict(approved=True,ids=found,source_sha256=plan['source_sha256'],plan_sha256=plan['plan_sha256'])
    output = root / 'private.pdf'
    run('redact',[source],output,{'privacy_selection':selection})
    with fitz.open(output) as doc:
        text = doc[0].get_text()
        if address in text or '512,45' not in text or doc[0].rotation != 90:
            raise ValueError('The installed redaction module changed the wrong area.')
    run('document-analysis',[output],report)
    result = json.loads(report.read_bytes())
    if not any(row.get('amount') == '512.45' and row['source']['page'] == 1 for row in result['rows']):
        raise ValueError('No source-linked amount in installed review.')
    spreadsheet = root / 'values.xlsx'
    run('document-analysis',[output],spreadsheet,{'format':'xlsx','receipt':result['receipt']})
    with zipfile.ZipFile(spreadsheet) as book:
        if 'xl/workbook.xml' not in book.namelist() or book.testzip() is not None:
            raise ValueError('Workbook is invalid.')
    copy = root / 'compressed.pdf'
    run('compress',[output],copy,dict(adaptive_compression=True,image_dpi=144,quality=85))
    with fitz.open(copy) as doc:
        if original != source.read_bytes() or '512,45' not in doc[0].get_text() or address in doc[0].get_text():
            raise ValueError('Original or visual privacy lost after compression.')
    print('Portable review: rotated privacy, linked BRL amount, Excel export and adaptive compression passed.', flush=True)


def ocr_fixture_font():
    """Use only in-memory font bytes supplied by the signed Python packages."""
    import io
    import fitz
    from PIL import ImageFont

    # MuPDF includes a Base-14 sans face. Pillow supplies its own scalable
    # Aileron fallback. Neither route searches for a font file on the Mac.
    try:
        return ImageFont.truetype(io.BytesIO(fitz.Font('helv').buffer), 60)
    except (OSError, RuntimeError, ValueError):
        return ImageFont.load_default(size=60)


def check_portable_ocr(root):
    """Require searchable results for both the OCR and verified PDF/A paths."""
    import fitz
    from PIL import Image, ImageDraw
    from pdf_engine import run

    font = ocr_fixture_font()
    phrase = 'PDF portable verification'
    with Image.new('RGB', (1600, 400), 'white') as image:
        ImageDraw.Draw(image).text((50, 100), phrase, fill='black', font=font)
        image.save(root / 'scan.png')
    with fitz.open() as pdf:
        page = pdf.new_page(width=800, height=200)
        page.insert_image(page.rect, filename=str(root / 'scan.png'))
        pdf.save(root / 'scan.pdf')
    with fitz.open(root / 'scan.pdf') as pdf:
        if len(pdf) != 1 or pdf[0].get_text().strip() or len(pdf[0].get_images()) != 1:
            raise RuntimeError('The portable OCR fixture must be image-only.')

    def require_recognition(path):
        with fitz.open(path) as pdf:
            if len(pdf) != 1 or not pdf.is_pdf or pdf.is_repaired:
                raise RuntimeError('Invalid OCR output: ' + path.name)
            page = pdf[0]
            # Tesseract versions may punctuate or wrap the same line
            # differently. Every word must still be extractable and searchable.
            text = page.get_text().casefold()
            if any(word.casefold() not in text or not page.search_for(word)
                   for word in phrase.split()):
                raise RuntimeError('Missing searchable text in ' + path.name)

    subprocess.run(['ocrmypdf', '--force-ocr', '--output-type', 'pdf', '--optimize', '0',
                    '-l', 'eng', str(root / 'scan.pdf'), str(root / 'ocr.pdf')],
                   check=True, capture_output=True, timeout=180)
    require_recognition(root / 'ocr.pdf')
    run('pdfa', [root / 'scan.pdf'], root / 'archived.pdf', dict(language='eng', archive_profile='2b'))
    require_recognition(root / 'archived.pdf')


def main():
    app = Path(sys.argv[1]).resolve(strict=True)
    runtime = app / 'Contents/Resources/runtime'
    if not sys.prefix.startswith(str(runtime) + os.sep):
        raise RuntimeError('Python escaped the bundled runtime: ' + sys.prefix)
    helpers = Path(__file__).resolve().parent
    allowed_import_roots = (runtime, helpers, app / 'Contents/Resources/engine')
    for entry in sys.path:
        # A non-existent stdlib zip path is normal, but it must still resolve
        # under this bundle. Empty entries would enable imports from cwd.
        if not entry or not any(Path(entry).resolve().is_relative_to(root) for root in allowed_import_roots):
            raise RuntimeError('Python retained an external import path: ' + str(entry))
    for location in (sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix, sys.executable):
        if not Path(location).resolve().is_relative_to(runtime):
            raise RuntimeError('Python retained an external runtime location: ' + str(location))
    # Load the native bridge under the same dependency isolation as the
    # document engine. Never query a user's certificates in a self-test.
    import Security
    import Foundation
    import objc
    for module in (Security, Foundation, objc):
        if not Path(module.__file__).resolve().is_relative_to(runtime):
            raise RuntimeError('The signing bridge escaped the portable runtime.')
    for function in ('SecItemCopyMatching','SecIdentityCopyPrivateKey','SecIdentityCopyCertificate',
                     'SecKeyCreateSignature','SecKeyIsAlgorithmSupported'):
        if not callable(getattr(Security,function,None)):
            raise RuntimeError('Unavailable macOS identity interface: '+function)
    trust_paths = ssl.get_default_verify_paths()
    for location in (trust_paths.cafile, trust_paths.capath):
        if not location or not Path(location).resolve().is_relative_to(runtime):
            raise RuntimeError('Python TLS trust escaped the bundled runtime.')
    if ssl.create_default_context().cert_store_stats()['x509'] == 0:
        raise RuntimeError('Bundled TLS trust store contains no valid certificates.')
    # -I intentionally omits the script directory; permit only this signed
    # distribution helper directory, without restoring cwd or host packages.
    sys.path.insert(0, str(helpers))
    from app_intents_metadata import verify
    verify(app / 'Contents/Resources')
    for name in ('qpdf', 'gs', 'ocrmypdf', 'tesseract', 'soffice', 'java', 'fc-match', 'fc-conflist'):
        executable = shutil.which(name)
        if not executable or not Path(executable).is_relative_to(runtime):
            raise RuntimeError('External or missing executable: ' + name)
    fontconfig = runtime / 'share/fontconfig'
    if (os.environ.get('FONTCONFIG_FILE') != str(fontconfig / 'fonts.conf')
            or os.environ.get('FONTCONFIG_PATH') != str(fontconfig)):
        raise RuntimeError('Fontconfig did not use its private configuration.')
    configurations = subprocess.check_output(['fc-conflist'], text=True, timeout=60)
    allowed_configurations = [fontconfig / 'fonts.conf', *(fontconfig / 'conf.d').glob('*.conf')]
    active = [line for line in configurations.splitlines() if line.startswith('+ ')]
    if not active or any(not any(line.startswith('+ ' + str(path) + ':')
                                for path in allowed_configurations) for line in active):
        raise RuntimeError('Fontconfig loaded an external configuration.')
    matched_font = subprocess.check_output(['fc-match', '--format=%{file}', 'sans-serif'],
                                           text=True, timeout=60).strip()
    if not matched_font or not Path(matched_font).is_file():
        raise RuntimeError('Private fontconfig could not find an installed font.')
    import fitz
    from docx import Document
    from playwright.sync_api import sync_playwright
    import pyhanko.sign.signers
    sys.path.insert(0, str(app / 'Contents/Resources/engine'))
    from pdf_engine import run
    from pdf_standards import validator_paths
    languages = subprocess.check_output(['tesseract', '--list-langs'], text=True)
    if not all(language in languages.splitlines() for language in ('eng', 'por')):
        raise RuntimeError('Bundled Portuguese/English OCR data is incomplete.')
    validator_paths()
    with tempfile.TemporaryDirectory(prefix='pdf-portable-check-') as directory:
        root = Path(directory)
        source = root / 'source.pdf'
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((72, 72), 'PDF portable verification')
            pdf.save(source)
        run('rotate', [str(source)], str(root / 'rotated.pdf'), {'degrees': 90})
        with fitz.open(root / 'rotated.pdf') as pdf:
            assert pdf[0].rotation == 90 and 'portable verification' in pdf[0].get_text()
        check_document_copies(root,source)
        check_review_tools(root)
        check_qpdf_crypto(root, source, runtime / 'bin/qpdf')
        print('Portable qpdf: AES-128 authentication, incorrect passwords, AES-256 and independent text passed.', flush=True)
        run('validate-pdfua', [str(source)], str(root / 'standards.json'), {})
        report = json.loads((root / 'standards.json').read_text())
        assert report['compliant'] is False and report['counts']['failedRules'] > 0
        run('verify-signatures', [str(source)], str(root / 'signatures.json'), {})
        assert json.loads((root / 'signatures.json').read_text())['signature_count'] == 0
        office = Document(); office.add_paragraph('PDF portable Office verification')
        office.save(root / 'office.docx')
        run('office', [str(root / 'office.docx')], str(root / 'office.pdf'), {})
        with fitz.open(root / 'office.pdf') as pdf:
            assert 'portable Office verification' in pdf[0].get_text()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content('<h1>PDF portable browser verification</h1>')
                page.pdf(path=str(root / 'browser.pdf'))
            finally:
                browser.close()
        with fitz.open(root / 'browser.pdf') as pdf:
            assert 'portable browser verification' in pdf[0].get_text()
        subprocess.run(['qpdf', '--check', str(source)], check=True, capture_output=True)
        subprocess.run(['gs', '-dBATCH', '-dNOPAUSE', '-sDEVICE=pdfwrite',
                        '-sOutputFile=' + str(root / 'ghostscript.pdf'), str(source)], check=True, capture_output=True)
        check_portable_ocr(root)
    print('Portable runtime: Python/TLS paths, private fontconfig, Office, browser, Ghostscript, qpdf, OCR and standards passed.', flush=True)


def run_main():
    # The imported engine does not install its CLI cancellation handler. TERM
    # must unwind its OwnedProcess finally blocks before the outer supervisor
    # kills this process group and removes the private IPC namespace.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from portable_isolation import ValidationInterrupted, cooperative_signals
    try:
        with cooperative_signals(): main()
    except ValidationInterrupted as error:
        raise SystemExit(128 + error.number)


if __name__ == '__main__': run_main()
