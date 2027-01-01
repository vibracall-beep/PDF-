"""Conservative, opt-in photographic reduction. No text, page or form rewrite."""
from __future__ import annotations

from io import BytesIO
import math
import zlib

from PIL import Image, ImageChops


_MAX_PIXELS = 24_000_000
_MAX_BYTES = 80 * 1024**2
# Leaving an unfamiliar image intact is safer than recoding its samples.
_SIMPLE_KEYS = {
    "Type", "Subtype", "Width", "Height", "Length", "BitsPerComponent",
    "ColorSpace", "Filter", "DecodeParms", "OC", "StructParent", "Name"
}


def _photographic(image):
    """Reject sparse palettes, paper, and local hard edges at native resolution.

    Entire images are retained if even one tile looks like text/line work.
    A thumbnail alone can turn single-pixel rules into smooth gray patches.
    """
    if min(image.size) < 160 or image.width * image.height > _MAX_PIXELS:
        return False
    gray = image if image.mode == "L" else image.convert("L")
    counts = gray.histogram()
    total = gray.width * gray.height
    if (sum(n >= total / 5000 for n in counts) < 64
            or max(counts) > total * 0.16
            or sum(counts[:15] + counts[241:]) > total * 0.35):
        return False

    # Check adjacent pixels in both directions. Include an overlap so a
    # thin line at a tile edge cannot fall between two inspection regions.
    details = 0
    for y in range(0, gray.height, 128):
        for x in range(0, gray.width, 128):
            tile = image.crop((x, y, min(x + 129, gray.width), min(y + 129, gray.height)))
            w, h = tile.size
            if w < 2 or h < 2:
                continue
            base = tile.crop((0, 0, w - 1, h - 1))
            for dx, dy in ((1, 0), (0, 1)):
                neighbor = tile.crop((dx, dy, w - 1 + dx, h - 1 + dy))
                delta = ImageChops.difference(base, neighbor).histogram()
                # Inspect each component as well as the global luminance.
                # A colored rule may have exactly the brightness of its background.
                limit = max(12, (w - 1) * (h - 1) // 180)
                for offset in range(0, len(delta), 256):
                    if sum(delta[offset + 100:offset + 256]) >= limit:
                        return False
                    details += sum(delta[offset + 3:offset + 50]) / len(image.getbands())
    return details > total * 0.06


def _candidate(doc, xref, ratio, quality):
    """Return an encoded replacement only if it saves bytes and decodes cleanly."""
    compression = doc.xref_get_key(xref, "Filter")[1]
    mode = {"/DeviceRGB": "RGB", "/DeviceGray": "L"}[doc.xref_get_key(xref, "ColorSpace")[1]]
    original = doc.xref_stream_raw(xref)
    if not original or len(original) > _MAX_BYTES:
        return None
    baseline = len(original)
    if compression == "null":
        # The ordinary save path already deflates uncompressed samples.
        baseline = min(baseline, len(zlib.compress(original)))
    data = original if compression == "/DCTDecode" else doc.extract_image(xref)["image"]
    with Image.open(BytesIO(data)) as image:
        if (image.mode != mode or image.info.get("icc_profile")
                or any(key in image.info for key in ("exif", "transparency"))
                or image.size != tuple(int(doc.xref_get_key(xref, key)[1]) for key in ("Width", "Height"))
                or not _photographic(image)):
            return None
        size = tuple(math.ceil(n * ratio) for n in image.size)
        if min(size) < 32 or max(size) >= max(image.size):
            return None
        reduced = image.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
        buf = BytesIO()
        reduced.save(buf, format="JPEG", optimize=True, quality=quality, subsampling=0)
        if buf.tell() >= baseline * 0.95:
            return None
        buf.seek(0)
        with Image.open(buf) as verified:
            verified.load()
            if verified.mode != mode or verified.size != size:
                return None
        return buf.getvalue(), size


def _supported(doc, xref):
    if set(doc.xref_get_keys(xref)) - _SIMPLE_KEYS:
        return False
    def get(key):
        return doc.xref_get_key(xref, key)
    return (get("BitsPerComponent") == ("int", "8")
            and get("ColorSpace")[1] in ("/DeviceRGB", "/DeviceGray")
            and get("Filter")[1] in ("null", "/DCTDecode", "/FlateDecode")
            and get("DecodeParms")[1].replace(" ", "") in ("null", "<<>>")
            and get("Length")[0] == "int" and 0 < int(get("Length")[1]) <= _MAX_BYTES)


def compress_photos(doc, pages, dpi, quality):
    """Use the longest placement along each source axis, including rotations."""
    selected = set(pages)
    protected = set()
    ratios = {}
    for index, page in enumerate(doc):
        items = page.get_images(full=True)
        # get_image_rects may decode the other images on a page to match
        # hashes. Avoid that path on a page with oversized rasters.
        oversized = any(item[2] * item[3] > _MAX_PIXELS for item in items)
        for xref, mask, width, height, *_ in items:
            if mask:
                protected.update((xref, mask))
            if (oversized or index not in selected or min(width, height) < 160
                    or xref in protected or not _supported(doc, xref)):
                protected.add(xref)
                continue
            for _, transform in page.get_image_rects(xref, transform=True):
                w = math.hypot(transform.a, transform.b)
                h = math.hypot(transform.c, transform.d)
                if not (0 < w < math.inf and 0 < h < math.inf):
                    protected.add(xref)
                    break
                ratio = max(math.ceil(w * dpi / 72) / width, math.ceil(h * dpi / 72) / height)
                ratios[xref] = max(ratio, ratios.get(xref, 0))
    for xref, ratio in ratios.items():
        if xref in protected or not 0 < ratio < 1:
            continue
        try:
            candidate = _candidate(doc, xref, ratio, quality)
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
        if candidate is None:
            continue
        # Keep the original object, color space, membership, marked-content
        # links and invocation order. A write error aborts the whole output.
        encoded, (width, height) = candidate
        doc.update_stream(xref, encoded, compress=False)
        doc.xref_set_key(xref, "Filter", "/DCTDecode")
        doc.xref_set_key(xref, "DecodeParms", "null")
        doc.xref_set_key(xref, "Width", str(width))
        doc.xref_set_key(xref, "Height", str(height))
