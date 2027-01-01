"""Export editable cells and verify the real PDF rendered by LibreOffice."""
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
import unittest

import fitz

sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_office_fidelity import styled_table
from pdf_engine import run


class OfficeRoundTripFidelityTests(unittest.TestCase):
    def test_table_text_survives_all_three_native_office_formats(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=styled_table(root/'source.pdf')
            before=source.read_bytes()
            with fitz.open(source) as doc:
                expected=Counter(doc[0].get_text().split())
            for operation,suffix in [('word','docx'),('powerpoint','pptx'),('excel','xlsx')]:
                with self.subTest(operation=operation):
                    office=root/('table.'+suffix)
                    run(operation,[source],office)
                    exported=office.read_bytes()
                    audit=root/('audit-'+suffix)
                    run('conversion-audit',[source,office],audit)
                    report=json.loads((audit/'report.json').read_text())
                    with fitz.open(audit/'roundtrip.pdf') as restored:
                        words=Counter(word for page in restored for word in page.get_text().split())
                    for word,count in expected.items():
                        self.assertEqual(words[word],count,(word,words))
                    counts=report['editable_structure']['counts']
                    if suffix=='xlsx': self.assertEqual(counts['merged_ranges'],2)
                    else: self.assertEqual(counts['tables'],1)
                    self.assertTrue(report['review_required'])
                    self.assertFalse(report['conformance_claim'])
                    self.assertEqual(report['metrics']['source_word_recall'],1)
                    page=report['metrics']['pages'][0]
                    self.assertEqual(page['rgb_render_dpi'],96)
                    self.assertGreater(page['mean_rgb_difference'],0)
                    self.assertEqual(len(page['rgb_difference_bounds_px']),4)
                    self.assertIn('word_sequence_matches',page)
                    markup=(audit/'comparison.html').read_text()
                    self.assertIn('Conferência da conversão',markup)
                    self.assertIn('Contagem de palavras',markup)
                    self.assertEqual(office.read_bytes(),exported)
                    self.assertEqual(source.read_bytes(),before)
            self.assertFalse(list(root.glob('.pdf-output-*')))
            self.assertFalse(list(root.glob('.conversion-audit-*')))
