"""Inspect actual page dictionaries and 3D annotations without opening a model."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from print_inspection import inspect_structure
from tests.test_engineering_preflight import packet, CLAIM


class PrintGeometryTests(unittest.TestCase):
    def inspect(self, prepare):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'Planta.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=600)
                doc.set_xml_metadata(packet(CLAIM).decode())
                prepare(doc, page)
                data = doc.tobytes().replace(b'%PDF-1.7', b'%PDF-1.6', 1)
                source.write_bytes(data)
            report = inspect_structure(source)
            self.assertEqual(hashlib.sha256(data).digest(), hashlib.sha256(source.read_bytes()).digest())
            self.assertFalse(report['pdfx_checks']['independently_certified'])
            self.assertIsNone(report['pdfx_checks']['conformant'])
            self.assertFalse(report['pdfe_checks']['independently_certified'])
            self.assertIsNone(report['pdfe_checks']['conformant'])
            return report

    def boxes(self, attrs):
        def prepare(doc, page):
            for name, value in attrs.items():
                doc.xref_set_key(page.xref, name, value)
        report = self.inspect(prepare)
        result = report['pages'][0]['page_boxes']
        check = next(item for item in report['pdfx_checks']['checks'] if item['code']=='page-boxes')
        self.assertEqual(result['valid'], check['status']=='passed')
        return result

    def test_declared_margins_normalize_opposite_corners_without_using_rendered_bounds(self):
        boxes = self.boxes({'TrimBox':'[380 570 20 30]', 'BleedBox':'[10 23 395 594]', 'Rotate':'90'})
        self.assertTrue(boxes['valid'])
        self.assertEqual(boxes['declared']['TrimBox'], [20, 30, 380, 570])
        self.assertEqual(boxes['bleed_margins'], dict(left=10, bottom=7, right=15, top=24))
        art = self.boxes({'ArtBox':'[30 50 350 470]'})
        self.assertTrue(art['valid'])
        self.assertIsNone(art['bleed_margins'])

    def test_invalid_missing_conflicting_and_clipped_print_regions_are_identified(self):
        for attrs, issue in (
            ({}, 'missing-final-box'),
            ({'TrimBox':'[10 10 300 450]', 'ArtBox':'[10 10 300 450]'}, 'conflicting-final-boxes'),
            ({'TrimBox':'[30 20 30 100]'}, 'invalid-TrimBox'),
            ({'TrimBox':'[30 20 130 100 150]'}, 'invalid-TrimBox'),
            ({'TrimBox':'[30 20 130 (100)]'}, 'invalid-TrimBox'),
            ({'TrimBox':'[-1 0 390 500]'}, 'TrimBox-outside-media'),
            ({'TrimBox':'[25 0 390 500]', 'BleedBox':'[24 4 390 500]'}, 'TrimBox-outside-BleedBox'),
            ({'ArtBox':'[20 10 350 500]', 'CropBox':'[30 40 370 520]'}, 'ArtBox-outside-CropBox')):
            with self.subTest(attrs=attrs):
                boxes = self.boxes(attrs)
                self.assertIn(issue, boxes['issues'])
                self.assertFalse(boxes['valid'])
                self.assertIsNone(boxes['bleed_margins'])

    def test_inherited_media_and_crop_are_used_but_no_inherited_trim_is_assumed(self):
        def prepare(doc, page):
            parent = int(doc.xref_get_key(page.xref, 'Parent')[1].split()[0])
            doc.xref_set_key(page.xref, 'MediaBox', 'null')
            doc.xref_set_key(parent, 'MediaBox', '[0 0 400 600]')
            doc.xref_set_key(parent, 'CropBox', '[10 10 390 590]')
            doc.xref_set_key(parent, 'TrimBox', '[10 10 390 590]')
        boxes = self.inspect(prepare)['pages'][0]['page_boxes']
        self.assertEqual(boxes['inherited'], ['MediaBox', 'CropBox'])
        self.assertEqual(boxes['issues'], ['missing-final-box'])

    def test_actions_and_file_annotations_are_detected_without_copying_their_contents(self):
        def prepare(doc, page):
            doc.xref_set_key(page.xref, 'AA', '<< /O << /S /Named /N /NextPage >> >>')
            doc.xref_set_key(page.xref, 'Annots', '[<< /Subtype /FileAttachment /Rect [0 0 20 20] /FS (private-name) >>]')
        result = self.inspect(prepare)
        page = result['pages'][0]
        self.assertIn('annotation-1/FileAttachment', page['interactive_content'])
        self.assertIn('page-additional-actions', page['interactive_content'])
        self.assertNotIn('private-name', str(result))
        self.assertEqual(next(r for r in result['pdfx_checks']['checks'] if r['code']=='print-interactivity')['status'], 'failed')

    def test_wrong_metadata_types_and_malformed_name_tree_cannot_pass(self):
        def prepare(doc, page):
            info = doc.get_new_xref()
            doc.update_object(info, '<< /Title 22 /Trapped (/True) /GTS_PDFXVersion (PDF/X-3:2002) >>')
            doc.xref_set_key(-1, 'Info', f'{info} 0 R')
            doc.xref_set_key(doc.pdf_catalog(), 'Names', 'false')
        checks = {row['code']:row['status'] for row in self.inspect(prepare)['pdfx_checks']['checks']}
        self.assertEqual(checks['pdfx3-declaration'], 'passed')
        for name in ('title', 'trapped', 'no-attached-files-or-javascript'):
            self.assertEqual(checks[name], 'failed')

    def model(self, dictionary='/Type /3D /Subtype /U3D', content=b'sample data', reference=None,
              rectangle='[20 30 130 230]', payload=None):
        def prepare(doc, page):
            model = doc.get_new_xref()
            doc.update_object(model, '<< '+dictionary+' >>')
            doc.update_stream(model, content, compress=False)
            link = f'{model} 0 R'
            if reference is not None:
                indirection = doc.get_new_xref()
                doc.update_object(indirection, f'<< {reference} /3DD {link} >>')
                link = f'{indirection} 0 R'
            if payload is not None:
                link = payload
            doc.xref_set_key(page.xref, 'Annots', f'[<< /Subtype /3D /Rect {rectangle} /3DD {link} >>]')
        report = self.inspect(prepare)
        self.assertEqual(report['pdfe_checks']['status'], 'review')
        self.assertEqual(report['pdfe_checks']['three_d_annotations'], 1)
        item = report['pages'][0]['engineering']['models'][0]
        self.assertFalse(item['payload_verified'])
        return item

    def test_direct_and_indirect_model_references_are_distinguished_from_payload_validation(self):
        for reference in (None, '/Type /3DRef', ''):
            result = self.model(reference=reference)
            self.assertEqual(result['reference_dictionary'], reference is not None)
            self.assertEqual(result['issues'], [])
            self.assertEqual(result['encoded_bytes'], len(b'sample data'))

    def test_missing_broken_and_executable_model_references_require_review(self):
        for kw, issue in (
            (dict(content=b''), 'empty-stream'),
            (dict(payload='null'), 'missing-model'),
            (dict(payload='(3D)'), 'expected-3d-stream'),
            (dict(payload='<< /Type /3DRef >>'), 'missing-model'),
            (dict(rectangle='[0 0 0 1]'), 'invalid-annotation-rect'),
            (dict(reference='/Type /SomethingElse'), 'invalid-3d-reference-type'),
            (dict(dictionary='/Subtype /U3D /Type /Image'), 'invalid-stream-type'),
            (dict(dictionary='/Subtype (/U3D)'), 'unsupported-model-subtype'),
            (dict(dictionary='/Subtype /PRC'), 'unsupported-model-subtype'),
            (dict(dictionary='/Subtype /U3D /OnInstantiate (ignored)'), 'model-initialization-script'),
            (dict(dictionary='/Subtype /U3D /F (external)'), 'external-stream-file')):
            with self.subTest(issue=issue):
                self.assertIn(issue, self.model(**kw)['issues'])
