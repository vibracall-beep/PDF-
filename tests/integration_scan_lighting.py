"""Real Portuguese Tesseract, shaded paper and exact original image retention."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

import fitz
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from pdf_engine import run


def sample(path, blank=False):
    paper = Image.linear_gradient('L').resize((1050, 1600)).transpose(Image.Transpose.ROTATE_270)
    paper = paper.point(lambda n: 74 + n*.69)
    text = Image.new('L', paper.size, 255)
    if not blank:
        lines = ['Revisão dos documentos', 'Informações e créditos',
                 'Organização das páginas', 'Conferência do relatório']
        font = ImageFont.truetype(io.BytesIO(fitz.Font('helv').buffer), 55)
        for i, line in enumerate(lines):
            ImageDraw.Draw(text).text((110, 115+i*190), line, fill=195, font=font)
    ImageChops.subtract(paper, ImageOps.invert(text)).save(path)


class LightingRecognitionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='OCR iluminação ')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.png = self.root / 'foto.png'
        sample(self.png)

    def test_native_transport_keeps_coordinates_and_words_on_both_sides_of_shadow(self):
        original = self.png.read_bytes()
        result = self.root / 'transport.json'
        run('ocr-page', [self.png], result, {'language': 'pt'})
        packet = json.loads(result.read_text())
        self.assertEqual((packet['width'], packet['height']), (1600, 1050))
        words = packet['observations']
        self.assertGreaterEqual(sum(item['boundingBox']['origin']['x'] < .10 for item in words), 3)
        terms = {item['string'].lower() for item in words}
        self.assertTrue({'documentos', 'relatório'} & terms)
        self.assertGreaterEqual(len({'revisão', 'informações', 'organização', 'conferência'} & terms), 2)
        self.assertEqual(original, self.png.read_bytes())

    def test_review_and_searchable_copy_preserve_both_page_pixels_and_original_file(self):
        source, target = self.root / 'original.pdf', self.root / 'resultado.pdf'
        with fitz.open() as doc:
            page = doc.new_page(width=576, height=378)
            page.insert_image(page.rect, filename=str(self.png))
            page.set_rotation(90)
            doc.save(source)
        original = source.read_bytes()
        review = self.root / 'review.json'
        run('ocr-review', [source], review, {'language':'por', 'ocr_psm':3, 'ocr_deskew':True})
        report = json.loads(review.read_text())
        self.assertEqual(report['source_sha256'], hashlib.sha256(original).hexdigest())
        self.assertEqual(report['pages'][0]['preprocessing']['paper_lighting'], 'local-paper-contrast')
        self.assertEqual(report['pages'][0]['rotation'], 90)
        words = {w['text'].lower() for w in report['words']}
        self.assertGreaterEqual(len({'revisão', 'informações', 'organização', 'conferência'} & words), 3)
        run('ocr-apply', [source], target, {'source_sha256':report['source_sha256'], 'review_path':str(review)})
        with fitz.open(source) as before, fitz.open(target) as after:
            self.assertEqual(before[0].rotation, after[0].rotation)
            self.assertFalse(before[0].get_text().strip())
            self.assertEqual(before[0].get_pixmap().samples, after[0].get_pixmap().samples)
            self.assertTrue(words.issubset(set(after[0].get_text().lower().split())))
        self.assertEqual(original, source.read_bytes())

    def test_blank_shaded_paper_does_not_invent_words(self):
        sample(self.png, blank=True)
        response = self.root / 'blank.json'
        run('ocr-page', [self.png], response, {'language':'pt'})
        self.assertEqual(json.loads(response.read_text())['observations'], [])
