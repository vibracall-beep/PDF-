"""Exercise adaptive reductions through the real PDF publication path."""
import io
from pathlib import Path
import random
import sys
import tempfile
import unittest

import fitz
from PIL import Image, ImageCms, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from pdf_engine import run
from pdf_content import _embedded_image_profile


def continuous(mode="RGB"):
    # Deterministic continuous-tone target, gradient and fine grain.
    size = 960, 640
    rng = random.Random(247)
    ramp = Image.linear_gradient("L").resize(size)
    channels = []
    for _ in range(3):
        noise = Image.frombytes("L", size, rng.randbytes(size[0] * size[1]))
        channels.append(Image.blend(ramp, noise, 0.23))
    return channels[0] if mode == "L" else Image.merge("RGB", channels)


def encoded(image, fmt="PNG", **kwargs):
    output = io.BytesIO()
    image.save(output, format=fmt, **kwargs)
    return output.getvalue()


class AdaptiveCompressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def fixture(self, name, image, fmt="PNG", adjust=None, **kwargs):
        source = self.root / (name + ".pdf")
        with fitz.open() as pdf:
            page = pdf.new_page(width=460, height=560)
            xref = page.insert_image(fitz.Rect(40, 40, 280, 200), stream=encoded(image, fmt, **kwargs))
            pdf.xref_set_key(xref, "ColorSpace", "/DeviceGray" if image.mode == "L" else "/DeviceRGB")
            page.insert_text((48, 230), "Tabela 7 - Receita", fontsize=10)
            page.draw_line((40, 240), (340, 240), width=0.2)
            field = fitz.Widget()
            field.field_type = fitz.PDF_WIDGET_TYPE_TEXT
            field.field_name = "valor"
            field.field_value = "987.65"
            field.rect = fitz.Rect(40, 260, 160, 284)
            page.add_widget(field)
            if adjust:
                adjust(pdf, xref)
            pdf.save(source)
        return source

    def adaptive(self, source, **overrides):
        target = source.with_name(source.stem + "-adaptive.pdf")
        before = source.read_bytes()
        options = dict(image_dpi=72, quality=82, adaptive_compression=True)
        options.update(overrides)
        run("compress", [source], target, options)
        self.assertEqual(source.read_bytes(), before)
        return target

    def assert_preserved(self, original, result):
        with fitz.open(original) as left, fitz.open(result) as right:
            self.assertEqual(len(right), len(left))
            for first, second in zip(left, right):
                self.assertEqual(first.get_pixmap().samples, second.get_pixmap().samples)
                first_ref, second_ref = first.get_images()[0][0], second.get_images()[0][0]
                self.assertEqual(left.xref_stream(first_ref), right.xref_stream(second_ref))
                self.assertEqual(_embedded_image_profile(left, first_ref), _embedded_image_profile(right, second_ref))

    def test_rgb_and_gray_reduce_preserving_text_forms_color_and_vectors(self):
        for mode in ("RGB", "L"):
            for fmt in ("PNG", "JPEG"):
                with self.subTest(mode=mode, fmt=fmt):
                    source = self.fixture(mode + fmt, continuous(mode), fmt=fmt, quality=95)
                    target = self.adaptive(source)
                    with fitz.open(source) as original, fitz.open(target) as result:
                        page = result[0]
                        old = original[0].get_images()[0][0]
                        new = page.get_images()[0][0]
                        self.assertEqual(result.xref_get_key(new, "Filter")[1], "/DCTDecode")
                        self.assertEqual(page.get_images()[0][2:4], (240, 160))
                        self.assertLess(len(result.xref_stream_raw(new)), len(original.xref_stream_raw(old)))
                        self.assertEqual(_embedded_image_profile(result, new), _embedded_image_profile(original, old))
                        self.assertEqual(page.get_text(), original[0].get_text())
                        self.assertEqual(page.get_drawings(), original[0].get_drawings())
                        self.assertEqual([(w.field_name, w.field_value) for w in page.widgets()], [("valor", "987.65")])
                        self.assertEqual(page.get_image_rects(new), original[0].get_image_rects(old))

    def test_graphics_text_flat_art_and_single_pixel_rules_are_not_reencoded(self):
        for name in ("text", "flat", "rule", "graph"):
            with self.subTest(kind=name):
                image = continuous() if name == "rule" else Image.new("RGB", (960, 640), "white")
                draw = ImageDraw.Draw(image)
                if name == "text":
                    for y in range(20, 500, 14):
                        draw.text((36, y), "R$ 231,55 - compras / despesas", fill="black")
                elif name == "rule":
                    draw.line((0, 256, 959, 256), fill="black", width=1)
                elif name == "graph":
                    for x in range(40, 900, 36):
                        draw.rectangle((x, 70 + (x % 160), x + 24, 550), fill="navy")
                source = self.fixture(name, image)
                self.assert_preserved(source, self.adaptive(source))

    def test_icc_decode_mask_alpha_and_embedded_jpeg_profile_are_preserved(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        for name in ("icc", "decode", "mask", "alpha", "jpeg"):
            with self.subTest(kind=name):
                def adjust(pdf, ref):
                    if name == "icc":
                        icc = pdf.get_new_xref()
                        pdf.update_object(icc, "<< /N 3 /Alternate /DeviceRGB >>")
                        pdf.update_stream(icc, profile)
                        pdf.xref_set_key(ref, "ColorSpace", f"[/ICCBased {icc} 0 R]")
                    elif name == "decode":
                        pdf.xref_set_key(ref, "Decode", "[1 0 1 0 1 0]")
                    elif name == "mask":
                        pdf.xref_set_key(ref, "Mask", "[0 0 0 0 0 0]")
                image = continuous()
                if name == "alpha":
                    image.putalpha(128)
                params = dict(fmt="JPEG", quality=95, icc_profile=profile) if name == "jpeg" else {}
                source = self.fixture(name, image, adjust=adjust, **params)
                target = self.adaptive(source)
                self.assert_preserved(source, target)
                if name == "jpeg":
                    with fitz.open(target) as doc:
                        raw = doc.xref_stream_raw(doc[0].get_images()[0][0])
                        self.assertEqual(Image.open(io.BytesIO(raw)).info["icc_profile"], profile)

    def test_shared_photo_uses_largest_rotated_placement_and_honors_selection(self):
        def shared(doc, ref):
            doc.new_page(width=560, height=560).insert_image(fitz.Rect(20, 20, 340, 500), xref=ref, rotate=90)
        source = self.fixture("shared", continuous(), adjust=shared)
        self.assert_preserved(source, self.adaptive(source, pages="1"))
        all_pages = self.root / "all.pdf"
        run("compress", [source], all_pages, dict(image_dpi=72, adaptive_compression=True))
        with fitz.open(all_pages) as doc:
            self.assertEqual(doc[1].get_images()[0][2:4], (480, 320))
            self.assertEqual(doc[1].get_images()[0][0], doc[0].get_images()[0][0])

    def test_no_recompression_when_budget_met_or_larger_candidate(self):
        source = self.fixture("tiny", continuous(), fmt="JPEG", quality=20)
        self.assert_preserved(source, self.adaptive(source, image_dpi=300))
        # Re-encoding a low-quality JPEG at nearly its full size would grow it.
        another = self.fixture("budget", continuous(), fmt="JPEG", quality=35)
        self.assert_preserved(another, self.adaptive(another, image_dpi=270, quality=95))

    def test_manual_and_default_settings_keep_previous_behavior(self):
        source = self.fixture("manual", Image.new("RGB", (960, 640), "white"))
        target = self.root / "default.pdf"
        run("compress", [source], target)
        self.assert_preserved(source, target)
        for name, opts in (("legacy", {}), ("disabled", {"adaptive_compression": False})):
            output = self.root / (name + ".pdf")
            run("compress", [source], output, dict(image_dpi=72, quality=80, **opts))
            with fitz.open(output) as result:
                self.assertEqual(result[0].get_images()[0][2:4], (240, 160))

    def test_invalid_options_never_publish_a_partial_result(self):
        source = self.fixture("input", continuous())
        for flag in ("false", 1, None, True):
            target = self.root / "invalid.pdf"
            with self.assertRaises(ValueError):
                run("compress", [source], target, {"adaptive_compression": flag})
            self.assertFalse(target.exists())
            self.assertFalse(list(self.root.glob(".pdf-output-*")))
