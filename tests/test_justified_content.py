"""Reopen the result of a content transaction and inspect real glyph positions."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import fitz

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engine'))
from pdf_content import _justify_cids
from pdf_engine import run


class JustifiedParagraphTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.source=self.root/'original.pdf'
        with fitz.open() as doc:
            page=doc.new_page(width=500,height=600)
            page.insert_text((30,50),'First line here.\nSecond line here.',fontsize=12)
            page.insert_text((30,400),'Protected neighbour',fontsize=12)
            page.add_text_annot((360,410),'Annotation retained')
            doc.save(self.source)
        self.original=self.source.read_bytes()
        inspection=self.root/'inspection.json';run('content-inspect',[self.source],inspection)
        self.report=json.loads(inspection.read_text())
        self.paragraph=next(item for item in self.report['objects'] if item['kind']=='paragraph')
        self.text='Primeira linha de um texto que ocupa várias linhas na página. Outra  frase muito maior e completa.\nFinal.'

    def tearDown(self):
        self.assertEqual(self.original,self.source.read_bytes())
        self.assertFalse(list(self.root.glob('.pdf-output-*')))

    def replace(self,target,**kwargs):
        edit=dict(id=self.paragraph['id'],action='replace',text=self.text,rect=[32,145,232,310],
                  alignment='justify',line_spacing=1.5)
        edit.update(kwargs)
        run('content-apply',[self.source],target,dict(source_sha256=self.report['source_sha256'],edits=[edit]))

    def test_tracking_and_justification_preserve_letters_spaces_and_manual_breaks(self):
        for tracking in (0,0.6,-0.25):
            with self.subTest(tracking=tracking):
                target=self.root/f'justified-{tracking}.pdf'
                self.replace(target,character_spacing=tracking)
                with fitz.open(target) as doc:
                    page=doc[0];lines={}
                    for span in page.get_texttrace():
                        for glyph in span['chars']:
                            y=glyph[2][1]
                            if 145<y<310: lines.setdefault(round(y,3),[]).append(glyph)
                    rows=[lines[y] for y in sorted(lines)]
                    self.assertGreater(len(rows),3)
                    strings=[''.join(chr(glyph[0]) for glyph in row) for row in rows]
                    self.assertEqual(''.join(strings),self.text.replace('\n',''))
                    self.assertEqual(strings[-1],'Final.')
                    self.assertTrue(strings[-2].endswith('completa.'))
                    for row in rows[:-2]:
                        visible=[glyph for glyph in row if not chr(glyph[0]).isspace()]
                        self.assertAlmostEqual(visible[0][2][0],32,places=3)
                        self.assertAlmostEqual(visible[-1][3][2],232,places=3)
                    self.assertLess(rows[-1][-1][3][2],120)
                    advance=fitz.Font('helv').text_length('P',fontsize=12)+tracking
                    self.assertAlmostEqual(rows[0][1][2][0]-rows[0][0][2][0],advance,places=3)
                    self.assertIn('Protected neighbour',page.get_text())
                    self.assertNotIn('First line here.',page.get_text())
                    self.assertEqual(next(page.annots()).info['content'],'Annotation retained')

    def test_ambiguous_generated_spacing_stream_is_rejected(self):
        for stream in ('[<0001>]TJ','[<000100020003>]TJ [<000100020003>]TJ','(a b) Tj'):
            with self.subTest(stream=stream),self.assertRaises(ValueError):
                _justify_cids(stream,'a b',20,12)

    def test_justified_text_cannot_be_cut_off_or_overwrite_other_objects(self):
        target=self.root/'refused.pdf'
        for change in (dict(rect=[32,145,232,160]),dict(rect=[32,280,232,450]),dict(text='X'*150)):
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.replace(target,character_spacing=0.4,**change)
            self.assertFalse(target.exists())
