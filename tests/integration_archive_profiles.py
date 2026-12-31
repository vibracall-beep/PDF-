"""Exercise the three selectable profiles with a real Portuguese scan."""
import sys
import tempfile
import unittest
from pathlib import Path
import fitz
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engine'))
from pdf_engine import run

class PortugueseScanProfiles(unittest.TestCase):
    def test_verified_searchable_archives(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'digitalizacao.pdf'
            with fitz.open() as text:
                page=text.new_page()
                page.insert_text((60,110),'DOCUMENTO DE PAGAMENTO',fontsize=26)
                page.insert_text((60,180),'PARCELA MENSAL 12345',fontsize=23)
                raster=page.get_pixmap(dpi=200).tobytes('png')
            with fitz.open() as doc:
                page=doc.new_page();page.insert_image(page.rect,stream=raster);doc.save(source)
            original=source.read_bytes()
            for profile in ('1b','2b','3b'):
                with self.subTest(profile=profile):
                    out=root/(profile+'.pdf')
                    run('pdfa',[source],out,dict(language='por',archive_profile=profile))
                    with fitz.open(out) as result:
                        self.assertEqual(len(result),1)
                        layer=result[0].get_text()
                        for term in ('DOCUMENTO','PAGAMENTO','PARCELA','12345'):
                            self.assertIn(term,layer);self.assertTrue(result[0].search_for(term))
                        self.assertFalse(any(c in layer for c in ('\x00','\ufffd')))
                    self.assertEqual(source.read_bytes(),original)
