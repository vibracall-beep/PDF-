"""End-to-end local occurrence selection on synthetic Brazilian records."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'engine'))
from pdf_engine import run
from privacy_review import _matches


class PrivacyReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root/'source.pdf'
        self.target = self.root/'copy.pdf'
        self.mail = 'audit@example.test'
        with fitz.open() as doc:
            for rotation in (0, 90, 180, 270):
                page = doc.new_page(width=425, height=540)
                page.insert_text((44, 90), self.mail)
                page.insert_text((44, 140), 'CPF 111.222.333-44')
                page.insert_text((44, 200), self.mail)
                page.insert_text((44, 300), 'Texto preservado.')
                page.set_cropbox((20, 10, 410, 525))
                page.set_rotation(rotation)
            doc.new_page()
            doc.save(self.source)
        self.original = self.source.read_bytes()

    def tearDown(self):
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse(list(self.root.glob('.pdf-output-*')))

    def analyze(self, source=None, **options):
        target = self.root/('review-'+str(len(list(self.root.glob('review-*.json'))))+'.json')
        run('privacy-review', [source or self.source], target, options)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        return json.loads(target.read_bytes())

    @staticmethod
    def approve(review, ids):
        return dict(source_sha256=review['source_sha256'], plan_sha256=review['plan_sha256'],
                    approved=True, ids=ids)

    def test_patterns_extract_shapes_only_and_do_not_validate_identity(self):
        fixtures = [('CPF 123.123.123-12', 'cpf'), ('CNPJ 12.456.789/0001-23', 'cnpj'),
                    ('CNPJ AB.CDE.123/0001-84', 'cnpj'), ('RG 12.345.678-X', 'rg'),
                    ('CNH 12345678901', 'cnh'), ('NIS 111.11111.11-1', 'pis'),
                    ('Passaporte AB123456', 'passport'), ('WhatsApp 99999-1234', 'phone'),
                    ('Telefone +55 (11) 90000-1122', 'phone'), ('+5511900001234', 'phone'),
                    ('1190000-1234', 'phone'), ('11900001234', 'cpf_phone'), ('pessoa+abc@example.test', 'email')]
        for case, expected in fixtures:
            with self.subTest(expected=expected):
                result = _matches(case)
                self.assertEqual([kind for _, _, kind in result], [expected])
        self.assertEqual(_matches('R$ 1.234,56 em 20/02/2026, anexo 100'), [])
        self.assertEqual(_matches('CPF' + ' ' * 32000 + 'Não informado'), [])

    def test_report_exposes_neither_text_nor_a_preview_copy_in_logs(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = self.analyze()
        self.assertEqual(result['source_sha256'], sha256(self.original).hexdigest())
        self.assertEqual(result['without_text'], [5])
        self.assertEqual(len(result['suggestions']), 12)
        for term in [self.mail, '111.222.333-44', 'preservado']:
            self.assertNotIn(term, json.dumps(result)+output.getvalue())
        for entry in result['suggestions']:
            self.assertEqual(set(entry), {'id', 'page', 'kind', 'region'})

    def test_preview_regions_honor_rotation_crop_and_order(self):
        result = self.analyze(pages='4-1')
        self.assertEqual(result['pages'], [4, 3, 2, 1])
        with fitz.open(self.source) as doc:
            for candidate in result['suggestions']:
                page = doc[candidate['page']-1]
                region = candidate['region']
                rect = fitz.Rect(region[0]*page.rect.width, region[1]*page.rect.height,
                                 region[2]*page.rect.width, region[3]*page.rect.height)
                restored = rect * page.derotation_matrix
                matches = page.search_for(self.mail if candidate['kind'] == 'email' else '111.222.333-44')
                self.assertTrue(any(max(abs(p-q) for p,q in zip(restored, found)) < 0.01 for found in matches))

    def test_one_occurrence_on_each_page_without_globally_erasing_a_duplicate(self):
        result = self.analyze()
        ids = [f'p{i}-r1' for i in range(1,5)]
        run('redact', [self.source], self.target, dict(privacy_selection=self.approve(result, ids)))
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        with fitz.open(self.target) as doc:
            self.assertEqual(len(doc), 5)
            for i in range(4):
                page = doc[i]
                self.assertEqual(len(page.search_for(self.mail)), 1)
                self.assertGreater(page.search_for(self.mail)[0].y0, 140)
                self.assertIn('111.222.333-44', page.get_text())
                self.assertIn('Texto preservado', page.get_text())

    def test_rotated_cropped_text_redaction_preserves_the_existing_tool(self):
        run('redact', [self.source], self.target, {'text': self.mail})
        with fitz.open(self.target) as doc:
            self.assertEqual(len(doc), 5)
            for i in range(4):
                page = doc[i]
                self.assertEqual(page.rotation, i * 90)
                self.assertEqual(list(page.cropbox), [20, 10, 410, 525])
                self.assertFalse(page.search_for(self.mail))
                self.assertIn('111.222.333-44', page.get_text())

    def test_manual_area_remains_available_outside_the_review(self):
        with fitz.open(self.source) as doc:
            rect = list(doc[0].search_for('111.222.333-44')[0])
        run('redact', [self.source], self.target, {'rects': [rect], 'pages': '1-4'})
        with fitz.open(self.target) as doc:
            for i in range(4):
                page = doc[i]
                self.assertEqual(page.rotation, i * 90)
                self.assertEqual(len(page.search_for(self.mail)), 2)
                self.assertNotIn('111.222.333-44', page.get_text())

    def test_scan_without_text_warns_and_ocr_areas_remove_pixels_and_new_icc_metadata(self):
        from pdf_redaction import _icc_privacy_plan
        image_only = self.root/'image.pdf'
        scanned = self.root/'ocr.pdf'
        with fitz.open() as picture:
            page = picture.new_page(width=500, height=360)
            page.insert_text((40, 86), self.mail)
            page.insert_text((40, 153), 'Visible')
            pixmap = page.get_pixmap()
        with fitz.open() as doc:
            for rotation in [0, 90, 180, 270]:
                page = doc.new_page(width=500, height=360)
                page.insert_image(page.rect, pixmap=pixmap)
                page.set_rotation(rotation)
            doc.save(image_only)
            for page in doc:
                page.insert_text((40, 86), self.mail, render_mode=3)
                page.insert_text((40, 153), 'Visible', render_mode=3)
            rect = list(doc[0].search_for(self.mail)[0])
            doc.save(scanned)
        no_text = self.analyze(image_only)
        self.assertEqual(no_text['without_text'], [1, 2, 3, 4])
        self.assertEqual(no_text['suggestions'], [])
        result = self.analyze(scanned)
        ids = [item['id'] for item in result['suggestions']]
        self.assertEqual(ids, ['p1-r1', 'p2-r1', 'p3-r1', 'p4-r1'])
        self.assertEqual(result['without_text'], [])
        for name, options in [('review', {'privacy_selection': self.approve(result, ids)}),
                              ('manual', {'rects': [rect]})]:
            with self.subTest(name=name):
                output = self.root/(name+'.pdf')
                run('redact', [scanned], output, options)
                with fitz.open(output) as doc:
                    self.assertEqual(_icc_privacy_plan(doc), {})
                    self.assertEqual(len(doc), 4)
                    for page in doc:
                        self.assertNotIn(self.mail, page.get_text())
                        self.assertEqual(page.rotation, page.number * 90)
                        page.set_rotation(0)
                        rendered = page.get_pixmap()
                        self.assertEqual(rendered.pixel(50, 80), (0, 0, 0))
                        # Check outside the reviewed box against the original pixels.
                        start, end = 135 * pixmap.stride, 164 * pixmap.stride
                        self.assertEqual(rendered.samples[start:end], pixmap.samples[start:end])

    def test_changed_metadata_or_page_scope_invalidates_review(self):
        result = self.analyze(pages='2')
        selection = self.approve(result, ['p2-r2'])
        other = self.root/'changed.pdf'
        with fitz.open(self.source) as doc:
            doc.set_metadata({'title': 'Replaced'})
            doc.save(other)
        for src, pages in [(other, '2'), (self.source, '2-3')]:
            with self.assertRaisesRegex(ValueError, 'mudaram'):
                run('redact', [src], self.target, dict(pages=pages, privacy_selection=selection))
            self.assertFalse(self.target.exists())

    def test_no_unreviewed_rectangles_or_output_without_explicit_consent(self):
        result = self.analyze()
        proposal = self.approve(result, ['p1-r2'])
        for override in [dict(approved=False), dict(approved=1), dict(ids=[]), dict(ids=['p2-r9']),
                         dict(ids=['p1-r2', 'p1-r2']), dict(ids=[1]), dict(plan_sha256='0'*64),
                         dict(rects=[[0,0,1,1]])]:
            with self.assertRaises(ValueError):
                run('redact', [self.source], self.target, {'privacy_selection': {**proposal, **override}})
            self.assertFalse(self.target.exists())
        with self.assertRaises(ValueError):
            run('redact', [self.source], self.target, {'privacy_selection': proposal, 'text': 'Texto'})
        self.assertFalse(self.target.exists())

    def test_signed_off_review_cannot_be_replayed_in_a_generic_workflow(self):
        result = self.analyze()
        selection = self.approve(result, ['p1-r1'])
        for step in [dict(operation='privacy-review'), dict(operation='redact', options={'privacy_selection': selection})]:
            with self.assertRaises(ValueError):
                run('workflow', [self.source], self.target, {'steps': [step]})
            self.assertFalse(self.target.exists())

    def test_protected_copy_retains_its_password_and_permission_set(self):
        secret = 'Synthetic 4132'
        protected = self.root/'protected.pdf'
        with fitz.open(self.source) as doc:
            doc.save(protected, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=secret, owner_pw='Unrelated fixture')
        with self.assertRaises(ValueError):
            self.analyze(protected, password='wrong')
        result = self.analyze(protected, password=secret, pages='3')
        run('redact', [protected], self.target, {'password': secret, 'pages': '3',
            'privacy_selection': self.approve(result, ['p3-r2'])})
        with fitz.open(self.target) as doc:
            self.assertTrue(doc.needs_pass)
            self.assertTrue(doc.authenticate(secret))
            self.assertNotIn('111.222.333-44', doc[2].get_text())
            self.assertIn('111.222.333-44', doc[1].get_text())

    def test_output_stays_private_until_the_existing_sanitizer_approves(self):
        result = self.analyze()
        with patch('pdf_redaction.verify_saved', side_effect=ValueError('Independent audit refused')) as verify:
            with self.assertRaisesRegex(ValueError, 'audit refused'):
                run('redact', [self.source], self.target, {'privacy_selection': self.approve(result, ['p1-r1'])})
            verify.assert_called_once()
        self.assertFalse(self.target.exists())

    def test_read_limits_and_existing_destination(self):
        with patch('privacy_review.MAX_TEXT', 20), self.assertRaises(ValueError):
            self.analyze()
        with patch('privacy_review.MAX_MATCHES', 2), self.assertRaises(ValueError):
            self.analyze()
        result = self.analyze()
        self.target.write_bytes(b'Preserve')
        with self.assertRaises(ValueError):
            run('redact', [self.source], self.target, {'privacy_selection': self.approve(result, ['p1-r2'])})
        self.assertEqual(self.target.read_bytes(), b'Preserve')
