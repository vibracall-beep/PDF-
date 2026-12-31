"""Exercise the installer's actual image, OCR and PDF/A checks without host fonts."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import fitz
from PIL import ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'engine')]
import check_runtime
import pdf_engine


class PortableOCRTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='PDF sem fontes locais ')
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)

    def check_without_host_fonts(self, *, missing_primary):
        load = ImageFont.truetype
        choose = check_runtime.ocr_fixture_font

        def bytes_only(font, *args, **kwargs):
            self.assertTrue(callable(getattr(font, 'read', None)), 'The probe tried to open a host font.')
            return load(font, *args, **kwargs)

        def choose_for_probe():
            # Only the synthetic fixture is affected. OCR and archival
            # conversion run normally, including the independent validator.
            with patch.object(ImageFont, 'truetype', side_effect=bytes_only) as loader, \
                    patch.object(ImageFont, 'load_default', wraps=ImageFont.load_default) as fallback:
                if missing_primary:
                    with patch.object(fitz, 'Font', side_effect=RuntimeError('Base-14 font unavailable')):
                        font = choose()
                    fallback.assert_called_once_with(size=60)
                else:
                    font = choose()
                    fallback.assert_not_called()
                self.assertTrue(loader.called)
                return font

        with patch.object(check_runtime, 'ocr_fixture_font', side_effect=choose_for_probe) as selected:
            check_runtime.check_portable_ocr(self.directory)
            selected.assert_called_once_with()
        with fitz.open(self.directory / 'scan.pdf') as scan:
            self.assertFalse(scan[0].get_text().strip())
            self.assertEqual(len(scan[0].get_images()), 1)
        for name in ('ocr.pdf', 'archived.pdf'):
            with fitz.open(self.directory / name) as doc:
                for word in ('PDF', 'portable', 'verification'):
                    self.assertTrue(doc[0].search_for(word), (name, word))

    def test_bundled_font_without_arial(self):
        self.check_without_host_fonts(missing_primary=False)

    def test_independent_bundled_fallback_when_the_primary_font_is_unavailable(self):
        self.check_without_host_fonts(missing_primary=True)

    def test_partial_recognition_is_not_enough_for_either_output(self):
        def result(name, text):
            with fitz.open() as doc:
                doc.new_page().insert_text((72, 72), text)
                doc.save(self.directory / name)

        with patch.object(check_runtime.subprocess, 'run',
                          side_effect=lambda *a, **kw: result('ocr.pdf', 'verification')), \
                patch.object(pdf_engine, 'run') as archive:
            with self.assertRaisesRegex(RuntimeError, 'Missing searchable text in ocr'):
                check_runtime.check_portable_ocr(self.directory)
            archive.assert_not_called()
        with patch.object(check_runtime.subprocess, 'run',
                          side_effect=lambda *a, **kw: result('ocr.pdf', 'PDF portable verification')), \
                patch.object(pdf_engine, 'run', side_effect=lambda *a, **kw: result('archived.pdf', 'verification')):
            with self.assertRaisesRegex(RuntimeError, 'Missing searchable text in archived'):
                check_runtime.check_portable_ocr(self.directory)
