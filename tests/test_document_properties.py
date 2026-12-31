"""Prove the original remains intact and private source content is not copied."""
from pathlib import Path
import hashlib,json,sys,tempfile,unittest,subprocess,os
from unittest.mock import patch
import fitz
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engine'))
from pdf_engine import run

XMP='''<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:other="urn:extra" other:id="retained">
<dc:title><rdf:Alt><rdf:li xml:lang="x-default">Nome anterior</rdf:li></rdf:Alt></dc:title>
</rdf:Description></rdf:RDF></x:xmpmeta>'''
NEW=dict(title='Informações & Saúde',author='Arquivo local',subject='Revisão',keywords='café, três')

class PropertiesTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.source=self.root/'original.pdf';self.dest=self.root/'novo.pdf'
        self.make()
    def make(self,xmp=XMP,encrypted=False,redact=False,signature=False):
        with fitz.open() as doc:
            page=doc.new_page(width=310,height=510)
            page.insert_text((35,55),'Dados visiveis')
            page.insert_text((35,95),'NeverVisiblePrivateText',render_mode=3)
            page.insert_link({'kind':fitz.LINK_URI,'from':fitz.Rect(30,40,180,60),'uri':'https://example.invalid/private-link'})
            if redact:page.add_redact_annot((30,40,180,60))
            note=page.add_text_annot((120,210),'HiddenPrivateNote')
            note.set_flags(fitz.PDF_ANNOT_IS_HIDDEN)
            if signature:
                field=fitz.Widget();field.field_type=fitz.PDF_WIDGET_TYPE_SIGNATURE;field.field_name='Sign'
                field.rect=fitz.Rect(55,260,190,300);page.add_widget(field)
            page.set_rotation(90)
            doc.new_page()
            doc.embfile_add('attachment.bin',b'HiddenAttachment',filename='hidden.bin')
            doc.set_metadata(dict(author='PrivateAuthor',title='Nome anterior'))
            if xmp: doc.set_xml_metadata(xmp)
            kw=dict(encryption=fitz.PDF_ENCRYPT_AES_256,user_pw='test-input',owner_pw='owner-local') if encrypted else {}
            self.original=doc.tobytes(deflate=True,**kw);self.source.write_bytes(self.original)
            self.options=dict(source_sha256=hashlib.sha256(self.original).hexdigest(),password='test-input' if encrypted else '')
    def tearDown(self):
        self.assertEqual(self.original,self.source.read_bytes())
        self.assertFalse(list(self.root.glob('.pdf-output-*')))

    def test_blank_all_formats_orientations_and_page_counts(self):
        for paper in ('a3','a4','a5','letter','legal'):
            for landscape in (True,False):
                with self.subTest(paper=paper,landscape=landscape):
                    result=self.root/f'{paper}-{landscape}.pdf'
                    run('blank',[],result,dict(paper=paper,count=3,landscape=landscape))
                    with fitz.open(result) as doc:
                        self.assertEqual(len(doc),3)
                        for page in doc:
                            self.assertEqual(page.rect.width>page.rect.height,landscape)
                            self.assertFalse(page.get_text())
    def test_blank_invalid_options_inputs_and_existing_paths(self):
        for settings in ({'count':0},{'count':501},{'count':1.3},{'paper':'other'},{'landscape':1}):
            with self.assertRaises(ValueError):run('blank',[],self.dest,settings)
        with self.assertRaises(ValueError):run('blank',[self.source],self.dest,{})
        with self.assertRaises(ValueError):run('blank',[],self.source,{})
        self.assertFalse(self.dest.exists())
    def test_cli_blank_with_stdin(self):
        proc=subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/'engine'/'pdf_engine.py'),
            'blank','--output',self.dest],env={**os.environ,'PDF_OPTIONS_STDIN':'1'},input=b'{"count":2}',capture_output=True)
        self.assertEqual(proc.returncode,0,proc.stderr)
        with fitz.open(self.dest) as doc:self.assertEqual(len(doc),2)
    def test_inspection_returns_only_editable_fields_and_counts(self):
        run('properties-inspect',[self.source],self.dest,{})
        raw=self.dest.read_text();v=json.loads(raw)
        for term in ['NeverVisiblePrivateText','HiddenAttachment','HiddenPrivateNote','private-link']:
            self.assertNotIn(term,raw)
        for key in ('links','annotations','hidden_annotations','attachments','invisible_runs'):
            self.assertEqual(v[key],1,key)
        self.assertTrue(v['xmp']);self.assertEqual(v['fields']['author'],'PrivateAuthor')
        self.assertEqual(v['source_sha256'],self.options['source_sha256'])
        self.assertEqual(self.dest.stat().st_mode&0o777,0o600)
    def test_update_preserves_xmp_extensions_original_pixels_and_attachments(self):
        run('properties-edit',[self.source],self.dest,dict(**self.options,fields=NEW))
        with fitz.open(self.dest) as doc,fitz.open(self.source) as original:
            self.assertEqual(doc[0].get_pixmap().samples,original[0].get_pixmap().samples)
            self.assertEqual(doc.embfile_get(0),b'HiddenAttachment')
            for k,v in NEW.items():self.assertEqual(doc.metadata[k],v)
            xmp=doc.get_xml_metadata()
            self.assertIn('retained',xmp);self.assertIn('Informações &amp; Saúde',xmp)
            self.assertNotIn('Nome anterior',xmp)
    def test_clearing_fields_preserves_other_content(self):
        run('properties-edit',[self.source],self.dest,dict(**self.options,fields={k:'' for k in NEW}))
        with fitz.open(self.dest) as doc:
            for k in NEW:self.assertFalse(doc.metadata[k])
            self.assertNotIn('Nome anterior',doc.get_xml_metadata())
            self.assertIn('NeverVisiblePrivateText',doc[0].get_text())
    def test_visual_export_has_only_approved_pixels_and_no_metadata(self):
        run('visual-copy',[self.source],self.dest,dict(**self.options,dpi=144,confirm_visual_export=True))
        with fitz.open(self.dest) as doc,fitz.open(self.source) as original:
            for page,before in zip(doc,original):
                self.assertEqual(page.rect,before.rect)
                pix=fitz.Pixmap(doc,page.get_images()[0][0])
                self.assertEqual(pix.samples,before.get_pixmap(dpi=144).samples)
                self.assertFalse(page.get_text());self.assertFalse(page.get_links())
                self.assertFalse(page.first_annot)
            self.assertFalse(doc.embfile_count());self.assertFalse(doc.metadata.get('author'));self.assertFalse(doc.get_xml_metadata())
            for n in range(1,doc.xref_length()):
                raw=doc.xref_object(n).encode()+(doc.xref_stream(n) or b'')
                for term in (b'HiddenAttachment',b'PrivateAuthor',b'private-link',b'NeverVisiblePrivateText',b'HiddenPrivateNote'):
                    self.assertNotIn(term,raw)
    def test_refuse_stale_source_and_unconfirmed_export(self):
        for operation in ('visual-copy','properties-edit'):
            with self.assertRaisesRegex(ValueError,'mudou'):
                run(operation,[self.source],self.dest,dict(fields=NEW,source_sha256='0'*64,confirm_visual_export=True))
        for confirm in (None,'yes',1,False):
            with self.assertRaisesRegex(ValueError,'Confirme'):
                run('visual-copy',[self.source],self.dest,dict(**self.options,confirm_visual_export=confirm))
        self.assertFalse(self.dest.exists())
    def test_refuse_ambiguous_xmp_and_unapproved_updates(self):
        self.make(XMP.replace('</rdf:Alt>','<rdf:li xml:lang="en">Keep</rdf:li></rdf:Alt>'))
        with self.assertRaisesRegex(ValueError,'idiomas'):run('properties-edit',[self.source],self.dest,dict(**self.options,fields=NEW))
        self.make(signature=True)
        with self.assertRaisesRegex(ValueError,'assinaturas'):run('properties-edit',[self.source],self.dest,dict(**self.options,fields=NEW))
        self.make()
        for invalid in (dict(NEW,author='\x00'),dict(NEW,title='a'*16385),{},dict(NEW,extra='x')):
            with self.assertRaises(ValueError):run('properties-edit',[self.source],self.dest,dict(**self.options,fields=invalid))
        self.assertFalse(self.dest.exists())
    def test_signed_or_encrypted_source_never_loses_protection_silently(self):
        self.make(encrypted=True,xmp=None)
        with self.assertRaises(ValueError):run('properties-inspect',[self.source],self.dest,{})
        with self.assertRaisesRegex(ValueError,'desbloqueada'):
            run('visual-copy',[self.source],self.dest,dict(**self.options,confirm_visual_export=True))
        run('properties-edit',[self.source],self.dest,dict(**self.options,fields=NEW))
        with fitz.open(self.dest) as out:
            self.assertTrue(out.needs_pass);self.assertTrue(out.authenticate('test-input'))
            self.assertEqual(out.metadata['title'],NEW['title'])
    def test_sensitive_visual_export_does_not_bake_pending_redactions(self):
        self.make(redact=True)
        with self.assertRaisesRegex(ValueError,'pendente'):
            run('visual-copy',[self.source],self.dest,dict(**self.options,confirm_visual_export=True))
        self.assertFalse(self.dest.exists())
    def test_operations_are_not_automatically_approved_for_unattended_workflows(self):
        for operation in ('blank','properties-inspect','properties-edit','visual-copy'):
            with self.assertRaises(ValueError):
                run('workflow',[self.source],self.dest,dict(steps=[dict(operation=operation)]))
    def test_refuse_ambiguous_xmp_qualifiers_and_doctype(self):
        for xmp in (XMP.replace('<rdf:Alt>', 'conflicting<rdf:Alt>'),
                    XMP.replace('</rdf:li>', '</rdf:li>conflicting'),
                    '<!DOCTYPE x:xmpmeta>'+XMP):
            self.make(xmp)
            with self.assertRaisesRegex(ValueError,'XMP'):
                run('properties-edit',[self.source],self.dest,dict(**self.options,fields=NEW))
            self.assertFalse(self.dest.exists())
    def test_visual_export_rejects_displaced_image_with_unchanged_pixels(self):
        original=fitz.Page.insert_image
        def shifted(page,rect,**options):
            return original(page,fitz.Rect(rect)+(5,0,5,0),**options)
        with patch.object(fitz.Page,'insert_image',shifted):
            with self.assertRaisesRegex(ValueError,'deslocada'):
                run('visual-copy',[self.source],self.dest,dict(**self.options,dpi=96,confirm_visual_export=True))
        self.assertFalse(self.dest.exists())
    def test_cancelled_export_does_not_publish_partial_copy(self):
        with patch.object(fitz.Page,'get_pixmap',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run('visual-copy',[self.source],self.dest,dict(**self.options,dpi=96,confirm_visual_export=True))
        self.assertFalse(self.dest.exists())
    def test_enormous_pages_refused_before_rendering(self):
        with fitz.open() as doc:
            doc.new_page(width=14000,height=14000)
            self.original=doc.tobytes();self.source.write_bytes(self.original)
            self.options['source_sha256']=hashlib.sha256(self.original).hexdigest()
        with patch.object(fitz.Page,'get_pixmap',side_effect=AssertionError('too many pixels')):
            for op in ('properties-edit','visual-copy'):
                with self.assertRaisesRegex(ValueError,'pixels'):
                    run(op,[self.source],self.dest,dict(**self.options,fields=NEW,dpi=96,confirm_visual_export=True))
                self.assertFalse(self.dest.exists())
    def test_literal_null_and_direct_information_dictionary_keep_unrelated_fields(self):
        for direct in (True,False):
            with fitz.open() as doc:
                doc.new_page()
                value='<< /Title (Old) /Trapped /False /CustomTag (Do not change) >>'
                if not direct:
                    ref=doc.get_new_xref();doc.update_object(ref,value);value=f'{ref} 0 R'
                doc.xref_set_key(-1,'Info',value)
                self.original=doc.tobytes();self.source.write_bytes(self.original)
            self.options['source_sha256']=hashlib.sha256(self.original).hexdigest()
            fields=dict(NEW,author='none',title='null')
            target=self.root/f'info{direct}.pdf'
            run('properties-edit',[self.source],target,dict(**self.options,fields=fields))
            with fitz.open(target) as doc:
                self.assertEqual(doc.metadata['title'],'null')
                self.assertEqual(doc.metadata['author'],'none')
                self.assertEqual(doc.xref_get_key(-1,'Info/Trapped'),('name','/False'))
                self.assertEqual(doc.xref_get_key(-1,'Info/CustomTag'),('string','Do not change'))
