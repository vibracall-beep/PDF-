"""Local, source-bound PDF properties, review and visual-only exports."""
from __future__ import annotations
import hashlib
import math
import unicodedata
from pathlib import Path

import fitz
from lxml import etree

FIELDS=('title','author','subject','keywords')
RDF='{http://www.w3.org/1999/02/22-rdf-syntax-ns#}'
DC='{http://purl.org/dc/elements/1.1/}'
XML_LANG='{http://www.w3.org/XML/1998/namespace}lang'
XMP_FIELDS={'title':(DC+'title','Alt'),'author':(DC+'creator','Seq'),
            'subject':(DC+'description','Alt'),'keywords':('{http://ns.adobe.com/pdf/1.3/}Keywords',None)}


def blank(output, options):
    from pdf_content import _save
    from pdf_engine import integer
    paper=options.get('paper','a4')
    landscape=options.get('landscape',False)
    if paper not in ('a3','a4','a5','letter','legal') or type(landscape)!=bool:
        raise ValueError('Escolha um tamanho e uma orientação de página válidos.')
    count=integer(options.get('count',1),'Número de páginas',1,500)
    width,height=fitz.paper_size(paper)
    if landscape: width,height=height,width
    with fitz.open() as doc:
        for _ in range(count): doc.new_page(width=width,height=height)
        _save(doc,output)
    with fitz.open(output) as doc:
        if len(doc)!=count or any(p.rect.width!=width or p.rect.height!=height for p in doc):
            raise ValueError('O documento em branco não preservou o formato escolhido.')


def values(doc):
    result={key:doc.metadata.get(key,'') or '' for key in FIELDS}
    if any(len(v.encode('utf-8'))>16384 for v in result.values()):
        raise ValueError('Há um campo de propriedades com mais de 16 KiB. A revisão foi interrompida.')
    return result


def report(doc,digest):
    if len(doc)>10000 or doc.xref_length()>500000:
        raise ValueError('A revisão aceita até 10.000 páginas e 500.000 objetos por PDF.')
    catalog=doc.pdf_catalog()
    def present(name):
        return doc.xref_get_key(catalog,name)[0]!='null'
    signals=dict(pages=len(doc),attachments=doc.embfile_count(),links=0,annotations=0,forms=0,
                 signatures=0,invisible_runs=0,pending_redactions=0,hidden_annotations=0,
                 script_tree=present('Names/JavaScript'),actions=present('OpenAction') or present('AA'),
                 layers=present('OCProperties'),xmp=present('Metadata'),encrypted=bool(doc.metadata.get('encryption')),
                 revisions=doc.version_count)
    for page in doc:
        for annot in page.annots() or ():
            signals['annotations']+=1
            if annot.type[0]==fitz.PDF_ANNOT_FILE_ATTACHMENT: signals['attachments']+=1
            if annot.type[0]==fitz.PDF_ANNOT_REDACT: signals['pending_redactions']+=1
            if annot.flags & (fitz.PDF_ANNOT_IS_HIDDEN|fitz.PDF_ANNOT_IS_NO_VIEW|fitz.PDF_ANNOT_IS_INVISIBLE):
                signals['hidden_annotations']+=1
        for field in page.widgets() or ():
            signals['forms']+=1
            if field.field_type==fitz.PDF_WIDGET_TYPE_SIGNATURE: signals['signatures']+=1
        signals['links']+=len(page.get_links())
        signals['invisible_runs']+=sum(t.get('type')==3 or t.get('opacity')==0 for t in page.get_texttrace())
    # Only editable fields and counts. No form values, links, scripts or text.
    return dict(version=1,source_sha256=digest,fields=values(doc),**signals)


def sync_xmp(doc,changed):
    """Synchronize only the selected document fields. Reject ambiguous RDF."""
    from engineering_preflight import XMP_LIMIT
    from print_inspection import _decode_icc_stage
    ref=doc.xref_xml_metadata()
    if not ref:
        if doc.xref_get_key(doc.pdf_catalog(),'Metadata')[0]!='null':
            raise ValueError('A referência XMP é inválida.')
        return
    raw=doc.xref_stream_raw(ref)
    encoding=doc.xref_get_key(ref,'Filter')
    if not raw or len(raw)>XMP_LIMIT: raise ValueError('O bloco XMP está vazio ou excede o limite de revisão.')
    if encoding[0]!='null':
        if encoding!=('name','/FlateDecode') or doc.xref_get_key(ref,'DecodeParms')[0]!='null':
            raise ValueError('O filtro XMP não permite sincronização segura.')
        try:
            raw=_decode_icc_stage(raw,'/FlateDecode',XMP_LIMIT)
        except ValueError:
            raise ValueError('O XMP comprimido está inválido ou excede o limite de revisão.') from None
    parser=etree.XMLParser(no_network=True,resolve_entities=False,load_dtd=False,huge_tree=False,recover=False)
    try: root=etree.fromstring(raw,parser)
    except etree.XMLSyntaxError:
        raise ValueError('O XMP não pôde ser interpretado. Nenhuma cópia foi salva.') from None
    if root.getroottree().docinfo.doctype: raise ValueError('O bloco XMP contém uma declaração externa ou interna.')
    rdf=[root] if root.tag==RDF+'RDF' else root.findall(RDF+'RDF')
    if len(rdf)!=1: raise ValueError('O XMP não tem um bloco RDF único.')
    descriptions=[desc for desc in rdf[0].findall(RDF+'Description') if desc.get(RDF+'about','')=='']
    if not descriptions:
        desc=etree.SubElement(rdf[0],RDF+'Description');desc.set(RDF+'about','');descriptions.append(desc)
    for field,text in changed.items():
        key,kind=XMP_FIELDS[field]
        existing=[(desc,el) for desc in descriptions for el in desc.findall(key)]
        attributes=[desc for desc in descriptions if key in desc.attrib]
        if len(existing)+len(attributes)>1:
            raise ValueError('O XMP contém valores concorrentes para a mesma propriedade.')
        target=descriptions[0]
        if attributes:
            target=attributes[0];del target.attrib[key]
        if existing:
            target,el=existing[0]
            if el.attrib or (len(el) and (not kind or len(el)!=1 or el[0].tag!=RDF+kind or el[0].attrib
                 or (el.text or '').strip() or (el[0].text or '').strip() or (el[0].tail or '').strip()
                 or len(el[0])>1 or any(li.tag!=RDF+'li' or len(li) or set(li.attrib)-{XML_LANG}
                 or li.get(XML_LANG,'x-default')!='x-default' or (li.tail or '').strip() for li in el[0]))):
                raise ValueError('O XMP contém autores, idiomas ou qualificadores adicionais. A edição preservou o original e foi interrompida.')
            target.remove(el)
        if text:
            node=etree.SubElement(target,key)
            if kind:
                node=etree.SubElement(etree.SubElement(node,RDF+kind),RDF+'li')
                if kind=='Alt': node.set(XML_LANG,'x-default')
            node.text=text
    doc.set_xml_metadata(etree.tostring(root.getroottree(),encoding='unicode'))


def _render_budget(doc,dpi):
    # Check both dimensions, not only the area. Round up to match renderer.
    total=0
    for page in doc:
        size=page.rect*fitz.Matrix(dpi/72,dpi/72)
        if not all(math.isfinite(v) and 1<=v<=65536 for v in (size.width,size.height)):
            raise ValueError('O tamanho da página ultrapassa os limites de renderização.')
        pixels=math.ceil(size.width)*math.ceil(size.height)
        total+=pixels
        if pixels>32_000_000 or total>200_000_000:
            raise ValueError('A cópia ultrapassa o orçamento de pixels. Reduza o DPI ou divida o documento.')


def update(doc,output,options,info):
    from pdf_content import _save
    from pdf_engine import open_pdf
    fields=options.get('fields')
    if not isinstance(fields,dict) or set(fields)!=set(FIELDS):
        raise ValueError('Revise os quatro campos de propriedades antes de salvar.')
    if any(not isinstance(value,str) or len(value.encode('utf-8'))>16384
           or any(unicodedata.category(c)=='Cc' and c not in '\n\t' for c in value) for value in fields.values()):
        raise ValueError('A propriedade contém caracteres ou comprimento inválidos.')
    changed={k:v for k,v in fields.items() if v!=info['fields'][k]}
    if not changed: raise ValueError('Nenhuma propriedade foi alterada.')
    if info['signatures'] or doc.get_sigflags()>0 or doc.xref_get_key(doc.pdf_catalog(),'Perms')[0]!='null':
        raise ValueError('Uma cópia regravada pode invalidar assinaturas. Faça a alteração no documento anterior à assinatura.')
    if info['encrypted'] and not (doc.permissions&fitz.PDF_PERM_MODIFY):
        raise ValueError('A origem restringe a modificação de propriedades.')
    _render_budget(doc,36)
    permissions,attachments=doc.permissions,doc.embfile_count()
    def fingerprint(page):
        pix=page.get_pixmap(dpi=36)
        return (tuple(page.rect),hashlib.sha256(page.get_text().encode('utf-8')).digest(),
                hashlib.sha256(pix.samples_mv).digest())
    proof=[fingerprint(page) for page in doc]
    if info['xmp']: sync_xmp(doc,changed)
    # Only write the fields under review. Replacing the whole dictionary can
    # discard a direct /Info, turn the PDF/X /Trapped name into a string or
    # interpret the literal user text "none" or "null" as deletion.
    kind,value=doc.xref_get_key(-1,'Info')
    if kind=='xref':
        source=int(value.split()[0])
        if doc.xref_is_stream(source): raise ValueError('As propriedades não são um dicionário de documento.')
        value=doc.xref_object(source,compressed=False)
    elif kind=='null':
        value='<<>>'
    elif kind!='dict':
        raise ValueError('As propriedades não são um dicionário de documento.')
    if not value.strip().startswith('<<'): raise ValueError('O dicionário de propriedades é inválido.')
    ref=doc.get_new_xref()
    doc.update_object(ref,value)
    for field,text in changed.items():
        doc.xref_set_key(ref,field.capitalize(),fitz.get_pdf_str(text) if text else 'null')
    doc.xref_set_key(-1,'Info',f'{ref} 0 R')
    doc.init_doc()
    expected_xmp=doc.get_xml_metadata() if info['xmp'] else ''
    _save(doc,output)
    # Full garbage collection may renumber objects. Compare against snapshots
    # captured before writing instead of dereferencing stale source objects.
    with open_pdf(output,options.get('password','')) as result:
        if (result.is_repaired or values(result)!=fields or len(result)!=len(proof)
                or result.permissions!=permissions or bool(result.metadata.get('encryption'))!=info['encrypted']
                or result.embfile_count()!=attachments or result.get_xml_metadata()!=expected_xmp):
            raise ValueError('Falha ao verificar as propriedades e a proteção da cópia.')
        for expected,page in zip(proof,result):
            if fingerprint(page)!=expected:
                raise ValueError('A alteração de propriedades modificaria o documento.')


def visible_copy(doc,output,options,info):
    from pdf_content import _save
    from pdf_engine import integer
    if options.get('confirm_visual_export') is not True:
        raise ValueError('Confirme a exportação de uma cópia visual sem texto pesquisável.')
    if info['encrypted']: raise ValueError('Abra uma cópia explicitamente desbloqueada antes da exportação visual.')
    if info['pending_redactions']: raise ValueError('Conclua a ocultação pendente antes de gerar a cópia visual.')
    dpi=integer(options.get('dpi',180),'Resolução',96,300)
    _render_budget(doc,dpi)
    proof=[]
    with fitz.open() as result:
        for page in doc:
            pix=page.get_pixmap(dpi=dpi,alpha=False,colorspace=fitz.csRGB,annots=True)
            target=result.new_page(width=page.rect.width,height=page.rect.height)
            target.insert_image(target.rect,pixmap=pix,keep_proportion=False)
            proof.append((pix.width,pix.height,hashlib.sha256(pix.samples_mv).digest()))
            del pix
        _save(result,output)
    with fitz.open(output) as saved:
        if (len(saved)!=len(doc) or saved.is_repaired or saved.embfile_count() or saved.get_xml_metadata()
                or saved.xref_get_key(-1,'Info')[0]!='null'):
            raise ValueError('Não foi possível verificar a cópia visual.')
        for page,target,expected in zip(doc,saved,proof):
            images=target.get_images()
            placements=target.get_image_info()
            if (len(images)!=1 or target.get_text() or target.first_annot or target.first_widget
                    or target.get_links() or target.get_drawings() or target.get_xobjects()
                    or max(abs(a-b) for a,b in zip(page.rect,target.rect))>0.01
                    or len(placements)!=1 or target.rotation!=0):
                raise ValueError('A exportação não preservou a geometria ou manteve estruturas interativas.')
            matrix=(target.rect.width,0,0,target.rect.height,0,0)
            if any(not math.isclose(a,b,abs_tol=0.01) for a,b in zip(placements[0]['transform'],matrix)):
                raise ValueError('A imagem exportada foi deslocada ou invertida.')
            pixels=fitz.Pixmap(saved,images[0][0])
            if (pixels.width,pixels.height,hashlib.sha256(pixels.samples_mv).digest())!=expected:
                raise ValueError('Os pixels incorporados diferem da imagem original da página.')
            del pixels


def properties(operation,source,output,options):
    from pdf_content import _source,_json
    doc,digest=_source(source,options)
    with doc:
        if operation!='properties-inspect' and options.get('source_sha256')!=digest:
            raise ValueError('O arquivo mudou. Repita a análise antes de criar a cópia.')
        info=report(doc,digest)
        if operation=='properties-inspect': _json(Path(output),info)
        elif operation=='properties-edit': update(doc,output,options,info)
        elif operation=='visual-copy': visible_copy(doc,output,options,info)
        else: raise ValueError('Operação de propriedades desconhecida.')
