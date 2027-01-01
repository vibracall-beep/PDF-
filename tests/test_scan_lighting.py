"""The OCR preview can remove broad shadows without editing a source image."""
from pathlib import Path
import sys
import unittest

from PIL import Image, ImageChops, ImageDraw, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from scan_analysis import balance_paper


class ScanLightingTests(unittest.TestCase):
    def test_flat_paper_frame_photographic_edge_and_small_inputs_keep_normal_path(self):
        flat = Image.new('L', (640, 640), 211)
        frame = flat.copy()
        ImageDraw.Draw(frame).rectangle((0, 0, 639, 639), outline=20, width=38)
        split = flat.copy()
        ImageDraw.Draw(split).rectangle((0, 0, 348, 639), fill=75)
        for image in (flat, frame, split, Image.linear_gradient('L'),
                      Image.new('RGB', (640, 640)), Image.new('L', (640, 640), 0)):
            original = image.tobytes()
            self.assertIsNone(balance_paper(image))
            self.assertEqual(image.tobytes(), original)

    def test_dark_gradients_are_not_treated_as_illuminated_white_paper(self):
        dark = Image.linear_gradient('L').resize((600, 640)).point(lambda v: v * .50)
        self.assertIsNone(balance_paper(dark))

    def test_gradual_shadows_on_either_axis_are_balanced_without_moving_strokes(self):
        paper = Image.linear_gradient('L').resize((720, 640)).point(lambda v: 75 + v * .66)
        for variant in (paper, ImageOps.flip(paper), paper.transpose(Image.Transpose.TRANSPOSE)):
            ink = Image.new('L', variant.size, 0)
            for i in range(60, 600, 105):
                ImageDraw.Draw(ink).rectangle((i, i, i+16, i+24), fill=68)
            source = ImageChops.subtract(variant, ink)
            original = source.tobytes()
            corrected = balance_paper(source)
            self.assertIsNotNone(corrected)
            self.assertEqual(source.tobytes(), original)
            self.assertEqual(source.size, corrected.size)
            self.assertEqual(corrected.point(lambda v: 255 if v < 125 else 0).tobytes(),
                             ink.point(lambda v: 255 if v else 0).tobytes())

    def test_blank_gradient_has_no_dark_marks_after_correction(self):
        paper = Image.linear_gradient('L').resize((1437, 879)).point(lambda v: 84 + v * .65)
        result = balance_paper(paper)
        self.assertIsNotNone(result)
        self.assertGreater(result.getextrema()[0], 212)
