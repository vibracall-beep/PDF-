"""Run the same production probes as the sealed installer, with a fresh workspace."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'engine'),str(ROOT/'scripts')]
import check_runtime


class PortableReviewTests(unittest.TestCase):
    def test_production_edit_review_redact_export_and_compress(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path)
            check_runtime.check_review_tools(root)
            self.assertEqual(sorted(p.name for p in root.iterdir()),
                ['compressed.pdf','content.json','contract.pdf','edit.pdf','edited.pdf','private.json','private.pdf','values.json','values.xlsx'])
            self.assertFalse(any(p.is_symlink() for p in root.iterdir()))
