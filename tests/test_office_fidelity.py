"""Inspect the actual editable Office objects and their comparison reports."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import fitz
from docx import Document
from docx.oxml.ns import qn
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engine'))
from document_layout import _comparison_metrics, _editable_structure, conversion_page_summary, page_elements
from pdf_engine import run


def styled_table(source, *, solid_header=True, product='Apple'):
    with fitz.open() as doc:
        page=doc.new_page(width=460,height=300)
        page.insert_text((40,25),'Narrative before table')
        if solid_header: page.draw_rect((40,40,400,80),color=None,fill=(0,0,0.6))
        for x in (40,280,400): page.draw_line((x,40),(x,160))
        page.draw_line((130,80),(130,160))
        for y in (40,80,160): page.draw_line((40,y),(400,y))
        page.draw_line((130,120),(400,120))
        for x,y,value in [(50,65,'Merged header'),(290,65,'Units'),(50,110,'Group'),
                          (140,105,product),(380,105,'10'),(140,145,'Orange'),(380,145,'20')]:
            face='hebo' if y==65 else 'heit' if x==140 else 'helv'
            ink=(1,1,1) if y==65 else (0.6,0,0) if x==140 else (0,0,0)
            page.insert_text((x,y),value,fontname=face,fontsize=12,color=ink)
        page.insert_text((40,200),'Narrative after table')
        doc.save(source)
    return source


class OfficeFidelityTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.source=styled_table(self.root/'source.pdf')
        self.original=self.source.read_bytes()

    def tearDown(self):
        self.assertEqual(self.original,self.source.read_bytes())
        self.assertFalse(list(self.root.glob('.pdf-output-*')))

    def test_pptx_editable_grid_geometry_styles_and_merges(self):
        target=self.root/'editable.pptx';run('powerpoint',[self.source],target)
        counts=_editable_structure(target.read_bytes(),'.pptx')['counts']
        self.assertEqual(counts['tables'],1)
        presentation=Presentation(target);slide=presentation.slides[0]
        tables=[shape for shape in slide.shapes if shape.has_table]
        self.assertEqual(len(tables),1)
        shape=tables[0];table=shape.table
        self.assertAlmostEqual(shape.left/presentation.slide_width,40/460,places=6)
        self.assertAlmostEqual(shape.width/presentation.slide_width,360/460,places=6)
        self.assertEqual(sum(col.width for col in table.columns),shape.width)
        self.assertEqual(sum(row.height for row in table.rows),shape.height)
        self.assertAlmostEqual(table.columns[0].width/shape.width,90/360,places=6)
        self.assertEqual(table.cell(0,0).span_width,2)
        self.assertEqual(table.cell(1,0).span_height,2)
        self.assertEqual([cell.text for cell in table.iter_cells() if not cell.is_spanned],
                         ['Merged header','Units','Group','Apple','10','Orange','20'])
        self.assertEqual(str(table.cell(0,0).fill.fore_color.rgb),'000099')
        header=table.cell(0,0).text_frame.paragraphs[0].runs[0]
        self.assertEqual(header.font.name,'Helvetica')
        self.assertTrue(header.font.bold)
        self.assertEqual(str(header.font.color.rgb),'FFFFFF')
        self.assertTrue(table.cell(1,1).text_frame.paragraphs[0].runs[0].font.italic)
        self.assertEqual([s.text for s in slide.shapes if s.has_text_frame],
                         ['Narrative before table','Narrative after table'])

    def test_word_and_slide_body_use_compatible_faces_without_editing_spelling(self):
        from document_layout import office_text_face
        self.assertEqual(office_text_face('KTRPLX+Helvetica-Oblique'),'Arial')
        self.assertEqual(office_text_face('KTRPLX+NotHelvetica'),'NotHelvetica')
        self.assertEqual(office_text_face('CustomSans'),'CustomSans')
        word=self.root/'body.docx';run('word',[self.source],word)
        slides=self.root/'body.pptx';run('powerpoint',[self.source],slides)
        paras=[p for p in Document(word).paragraphs if p.text]
        boxes=[shape.text_frame.paragraphs[0] for shape in Presentation(slides).slides[0].shapes if shape.has_text_frame]
        for group in (paras,boxes):
            self.assertEqual([p.text for p in group],['Narrative before table','Narrative after table'])
            self.assertEqual([p.runs[0].font.name for p in group],['Arial','Arial'])

    def test_word_and_excel_styles_keep_header_contrast_and_literal_strings(self):
        source=styled_table(self.root/'literal.pdf',product='=2+3')
        word=self.root/'styled.docx';run('word',[source],word)
        table=Document(word).tables[0]
        header=table.cell(0,0)
        self.assertEqual(header._tc.tcPr.find(qn('w:shd')).get(qn('w:fill')),'000099')
        self.assertTrue(header.paragraphs[0].runs[0].bold)
        self.assertEqual(str(header.paragraphs[0].runs[0].font.color.rgb),'FFFFFF')
        self.assertAlmostEqual(table.rows[0].height.pt,40)
        item=table.cell(1,1).paragraphs[0].runs[0]
        self.assertEqual(item.text,'=2+3')
        self.assertTrue(item.font.italic)
        self.assertEqual(item.font.size.pt,12)
        self.assertEqual(str(item.font.color.rgb),'990000')
        excel=self.root/'styled.xlsx';run('excel',[source],excel)
        counts=_editable_structure(excel.read_bytes(),'.xlsx')['counts']
        self.assertEqual(counts['merged_ranges'],2)
        self.assertNotIn('formula_cells',counts)
        book=load_workbook(excel);self.addCleanup(book.close)
        sheet=book.active
        header=next(c for row in sheet for c in row if c.value=='Merged header')
        self.assertEqual(header.fill.fgColor.rgb,'FF000099')
        self.assertEqual(header.font.color.rgb,'FFFFFFFF')
        item=sheet.cell(header.row+1,2)
        self.assertEqual((item.value,item.data_type),('=2+3','s'))
        self.assertTrue(item.font.italic)
        self.assertEqual(item.font.color.rgb,'FF990000')
        self.assertEqual(sheet.cell(header.row+1,3).alignment.horizontal,'right')

    def test_unverified_background_does_not_make_light_labels_invisible(self):
        source=styled_table(self.root/'white.pdf',solid_header=False)
        with fitz.open(source) as doc:
            table=next(item for item in page_elements(doc[0]) if item['type']==2)
            header=table['cell_styles'][0,0]
            self.assertNotIn('background',header)
            self.assertEqual(header['color'],0)

    def test_powerpoint_image_mode_and_orthogonal_editable_text(self):
        image=self.root/'image.pptx';run('powerpoint',[self.source],image,dict(mode='image'))
        counts=_editable_structure(image.read_bytes(),'.pptx')['counts']
        self.assertEqual(counts,{'pictures':1})
        source=self.root/'vertical.pdf';target=self.root/'vertical.pptx'
        with fitz.open() as doc:
            for rotation in (0,90,180,270):
                page=doc.new_page(width=300,height=300)
                page.insert_text((150,180),'Vertical',rotate=90,fontsize=12)
                page.set_rotation(rotation)
            doc.save(source)
        run('powerpoint',[source],target)
        presentation=Presentation(target)
        self.assertEqual(len(presentation.slides),4)
        for slide,rotation in zip(presentation.slides,(270,0,90,180)):
            shape=slide.shapes[0]
            self.assertEqual(shape.text,'Vertical')
            self.assertEqual(shape.rotation,rotation)
            self.assertGreater(shape.width,shape.height)

    def test_word_permutation_not_hidden_by_perfect_word_overlap(self):
        with fitz.open() as a,fitz.open() as b:
            a.new_page().insert_text((50,50),'PrivateAlpha PrivateBeta PrivateGamma')
            b.new_page().insert_text((50,50),'PrivateAlpha PrivateGamma PrivateBeta')
            a.new_page();b.new_page()
            metrics=_comparison_metrics(a,b)
            self.assertEqual(metrics['source_word_recall'],1)
            page=metrics['pages'][0]
            self.assertTrue(page['same_words_reordered'])
            self.assertFalse(page['word_sequence_matches'])
            self.assertEqual(page['first_word_difference'],2)
            self.assertIsNone(metrics['pages'][1]['word_sequence_matches'])
            with Image.new('RGB',(2,1),(0,0,255)) as delta:
                summary=conversion_page_summary(page,delta)
            self.assertAlmostEqual(page['mean_rgb_difference'],1/3)
            self.assertEqual(page['rgb_difference_bounds_px'],(0,0,2,1))
            self.assertIn('ordem diferente',summary)
            self.assertNotIn('Private',summary+json.dumps(metrics))

    def test_plain_pdf_comparison_keeps_its_existing_output(self):
        duplicate=self.root/'duplicate.pdf';duplicate.write_bytes(self.original)
        html=self.root/'comparison.html';run('compare-visual',[self.source,duplicate],html)
        markup=html.read_text()
        self.assertIn('Página 1: igual',markup)
        self.assertEqual(markup.count('data:image/png;base64,'),3)
        self.assertNotIn('Conferência da conversão',markup)

    def test_audit_rejects_large_combined_canvas_before_rgb_render(self):
        with fitz.open() as a,fitz.open() as b:
            a.new_page(width=6000,height=280)
            b.new_page(width=280,height=6000)
            with self.assertRaisesRegex(ValueError,'40 milhões de pixels'):
                _comparison_metrics(a,b)
