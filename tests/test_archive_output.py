"""Regression tests for the full OCR and PDF/A publication path."""
from pathlib import Path
import hashlib
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import fitz
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'engine'))
import pdf_engine
from archive_output import check_text_and_pages
from pdf_standards import parse_report


class ArchiveSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root/'original.pdf'
        self.dest = self.root/'cópia.pdf'
        with fitz.open() as pdf:
            pdf.new_page().insert_text((50,80),'Cópia de teste 12345')
            pdf.save(self.source)
        self.preserved = self.source.read_bytes()

    def test_no_downstream_edits_can_invalidate_a_verified_workflow_archive(self):
        from workflow_batch import validate_steps
        for steps in ([dict(operation='pdfa'),dict(operation='rotate')],
                      [dict(operation='pdfa',options=dict(archive_profile='wrong'))]):
            for batch in (True,False):
                with self.assertRaises(ValueError):
                    validate_steps(steps,pdf_engine.TOOLS,pdf_engine.PDF_OPERATIONS,batch=batch)
        for profile in ('1b','2b','3b'):
            validate_steps([dict(operation='pdfa',options=dict(archive_profile=profile))],
                           pdf_engine.TOOLS,pdf_engine.PDF_OPERATIONS)

    def tearDown(self):
        self.assertEqual(self.source.read_bytes(),self.preserved)
        self.assertFalse(any(item.name.startswith('.pdf-output-') for item in self.root.iterdir()))

    def copy(self, args, **kwargs):
        shutil.copyfile(args[-2], args[-1])

    def test_unknown_profiles_and_option_like_languages_never_reach_renderer(self):
        with patch('pdf_engine._external') as render:
            for key, value in [('archive_profile','4e'),('archive_profile',1),('language','--help'),
                               ('language','por\neng'),('language',None)]:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    pdf_engine.run('pdfa',[self.source],self.dest,{key:value})
            render.assert_not_called()

    def test_mismatched_report_never_publishes(self):
        base = dict(standard='pdfa',flavour='2b',input_sha256=hashlib.sha256(self.preserved).hexdigest(),compliant=True)
        for override in [dict(compliant=False),dict(input_sha256='0'*64),dict(flavour='1b'),dict(standard='pdfua')]:
            with self.subTest(override=override),patch('pdf_engine._external',self.copy),patch(
                    'pdf_standards.validate_pdf',return_value={**base,**override}),self.assertRaises(ValueError):
                pdf_engine.run('pdfa',[self.source],self.dest)
            self.assertFalse(self.dest.exists())

    def test_broken_text_layer_hidden_in_a_visually_intact_page_is_refused(self):
        def damage(command,**kwargs):
            with fitz.open(command[-2]) as pdf:
                page=pdf[0]
                page.insert_text((50,100),'INSERT', render_mode=3)
                ref=page.get_contents()[-1]
                old=pdf.xref_stream(ref)
                damaged=old.replace(b'494e53455254',b'0049004e0053004500520054')
                self.assertNotEqual(old,damaged)
                pdf.update_stream(ref,damaged)
                pdf.save(command[-1])
        for route in ('ocr','pdfa'):
            with self.subTest(route=route),patch('pdf_engine._external',damage),self.assertRaisesRegex(ValueError,'caracteres inválidos'):
                pdf_engine.run(route,[self.source],self.dest)
            self.assertFalse(self.dest.exists())

    def test_missing_pages_changed_geometry_and_dropped_words(self):
        with fitz.open(self.source) as before:
            for mutation in ['empty','size','lost','extra']:
                with self.subTest(mutation=mutation),fitz.open() as after:
                    page=after.new_page(width=351 if mutation=='size' else 595)
                    if mutation!='empty':
                        page.insert_text((50,80),'Cópia de teste' if mutation=='lost' else 'Cópia de teste 12345')
                    if mutation=='extra':after.new_page()
                    with self.assertRaises(ValueError):check_text_and_pages(before,after)

    def test_contradictory_verapdf_xml_or_wrong_profile_never_counts_as_pass(self):
        xml = ('<report><jobs><job><validationReport jobEndStatus="normal" isCompliant="true" '
               'profileName="PDF/A-2b validation profile"><details passedRules="123" passedChecks="500" '
               'failedChecks="0" failedRules="0"/></validationReport></job></jobs><batchSummary totalJobs="1" '
               'failedToParse="0" encrypted="0" outOfMemory="0" veraExceptions="0"/></report>')
        self.assertTrue(parse_report(xml,'pdfa','2b',{})['compliant'])
        for src,dest in [('PDF/A-2b','PDF/A-1b'),('passedRules="123"',''),('failedChecks="0"','failedChecks="1"'),
                         ('totalJobs="1"','totalJobs="2"'),('passedChecks="500"','passedChecks="-1"')]:
            with self.subTest(mutation=dest), self.assertRaises(RuntimeError):
                parse_report(xml.replace(src,dest),'pdfa','2b',{})
