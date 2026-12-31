"""Limited checks for engineering documents, independent of PDF/A-4e.

The declaration in XMP is evidence of a claim by a producer. We do not
create declarations for the user or interpret this check as certification.
"""
from lxml import etree

RDF='{http://www.w3.org/1999/02/22-rdf-syntax-ns#}'
IDENTIFIER='{http://www.aiim.org/pdfe/ns/id/}ISO_PDFEVersion'
XMP_LIMIT=2*1024*1024


def declaration(data):
    if len(data)>XMP_LIMIT:
        raise ValueError('XMP acima do limite de inspeção.')
    parser=etree.XMLParser(no_network=True,resolve_entities=False,load_dtd=False,
                           recover=False,huge_tree=False,remove_comments=True)
    root=etree.fromstring(data,parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError('Declarações de tipo de documento não são aceitas.')
    rdf=root if root.tag==RDF+'RDF' else root.find(RDF+'RDF')
    if rdf is None: return 'missing'
    if root is not rdf and len(root.findall(RDF+'RDF'))!=1: return 'ambiguous'
    claims=[]
    for desc in rdf.findall(RDF+'Description'):
        if IDENTIFIER in desc.attrib:
            if desc.get(RDF+'about','')!='': return 'ambiguous'
            claims.append(desc.get(IDENTIFIER))
        for tag in desc.findall(IDENTIFIER):
            if len(tag) or tag.attrib or desc.get(RDF+'about','')!='': return 'ambiguous'
            claims.append(tag.text or '')
    if not claims: return 'missing'
    if len(claims)!=1: return 'ambiguous'
    return 'declared' if claims[0]=='PDF/E-1' else 'mismatch'


def inspect(reader,version,pages,parser_mode):
    from print_inspection import _bounded_icc_data,_object,_raw,g
    state='missing'
    try:
        obj=_object(_raw(reader.root,'/Metadata'))
        if isinstance(obj,g.StreamObject) and str(obj.get('/Subtype'))=='/XML':
            # Reuse the bounded PDF stream decoder, with a smaller budget.
            state=declaration(_bounded_icc_data(obj,[XMP_LIMIT]))
        elif obj is not None and not isinstance(obj,g.NullObject):
            state='unsupported'
    except (ValueError,KeyError,RuntimeError,TypeError,OverflowError,etree.XMLSyntaxError):
        state='unreadable'
    checks=[]
    def add(code,passed,detail):
        checks.append(dict(code=code,status='passed' if passed else 'review',detail=detail))
    add('pdfe-identification',state=='declared','Declaração única PDF/E-1 no XMP do documento.')
    add('version-1.6',version==(1,6),'Versão efetiva observada '+'.'.join(map(str,version)))
    add('embedded-fonts',all(font['embedded'] for page in pages for font in page['fonts']),
        'Fontes declaradas com dados incorporados.')
    add('resource-coverage',parser_mode=='strict' and not any(page['uninspected'] for page in pages),
        'Leitura estrutural estrita e recursos inspecionados.')
    annotations=sum(page['engineering']['three_d'] for page in pages)
    malformed=sum(page['engineering']['missing_3d_data'] for page in pages)
    if annotations:
        add('3d-data-presence',not malformed,'Presença da referência 3DD nas anotações 3D.')
    return dict(profile='PDF/E-1',reference='ISO 24517-1:2008',identification=state,
                checks=checks,three_d_annotations=annotations,conformant=None,independently_certified=False,
                status='review' if any(row['status']=='review' for row in checks) else 'checks_passed',
                limitations=['Triagem estrutural. Uma autodeclaração não comprova conformidade.',
                             'Não executa conteúdo ativo nem valida dados 3D, geometria CAD ou a totalidade da norma.'])
