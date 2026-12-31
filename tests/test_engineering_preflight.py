"""Real PDF/E metadata, ambiguous declarations and independent geometry."""
from pathlib import Path
import hashlib,json,sys,tempfile,unittest
import fitz
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engine'))
from pdf_engine import run
from engineering_preflight import declaration,XMP_LIMIT


def packet(body,attributes=''):
    return ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:eng="http://www.aiim.org/pdfe/ns/id/" '+attributes+'>'
            +body+'</rdf:Description></rdf:RDF></x:xmpmeta>').encode()

CLAIM='<eng:ISO_PDFEVersion>PDF/E-1</eng:ISO_PDFEVersion>'

class EngineeringPreflight(unittest.TestCase):
    def test_element_attribute_and_alternate_prefix(self):
        self.assertEqual(declaration(packet(CLAIM)),'declared')
        self.assertEqual(declaration(packet('','eng:ISO_PDFEVersion="PDF/E-1"')),'declared')
        self.assertEqual(declaration(packet(CLAIM).replace(b'eng:',b'p:').replace(b'xmlns:eng',b'xmlns:p')),'declared')

    def test_misattribution_is_not_accepted(self):
        self.assertEqual(declaration(packet(CLAIM*2)),'ambiguous')
        self.assertEqual(declaration(packet(CLAIM).replace(b'pdfe/ns',b'pdfa/ns')),'missing')
        self.assertEqual(declaration(packet(CLAIM).replace(b'PDF/E-1',b'PDF/A-4e')),'mismatch')
        self.assertEqual(declaration(packet(CLAIM).replace(b'about=""',b'about="#other"')),'ambiguous')
        self.assertEqual(declaration(packet('<!--'+CLAIM+'-->')),'missing')
        with self.assertRaises(ValueError): declaration(b'<!DOCTYPE x>'+packet(CLAIM))
        with self.assertRaises(ValueError): declaration(b' '*(XMP_LIMIT+1))

    def inspect(self,meta=None,add=False):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'desenho.pdf';target=Path(tmp)/'preflight.json'
            with fitz.open() as doc:
                page=doc.new_page()
                if meta: doc.set_xml_metadata(meta.decode())
                if add:
                    ref=doc.get_new_xref();doc.update_object(ref,'<< /Type/Annot /Subtype/3D /Rect[10 10 30 30] >>')
                    doc.xref_set_key(page.xref,'Annots',f'[{ref} 0 R]')
                data=doc.tobytes(deflate=True).replace(b'%PDF-1.7',b'%PDF-1.6',1)
                source.write_bytes(data)
            run('print-preflight',[source],target,{})
            report=json.loads(target.read_text())
            self.assertEqual(hashlib.sha256(data).hexdigest(),report['source_sha256'])
            self.assertEqual(source.read_bytes(),data)
            self.assertFalse(report['independently_certified'])
            return report['structure']['pdfe_checks']

    def test_identified_pdf_is_never_certified(self):
        report=self.inspect(packet(CLAIM))
        self.assertEqual(report['status'],'checks_passed');self.assertEqual(report['identification'],'declared')
        self.assertIsNone(report['conformant']);self.assertFalse(report['independently_certified'])

    def test_missing_metadata_and_broken_3d_reference(self):
        for meta in [None,packet(CLAIM*2),packet('not a claim')]:
            self.assertEqual(self.inspect(meta)['status'],'review')
        result=self.inspect(packet(CLAIM),True)
        self.assertEqual(result['three_d_annotations'],1)
        self.assertEqual(result['status'],'review');self.assertIsNone(result['conformant'])
