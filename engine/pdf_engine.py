#!/usr/bin/env python3
"""Local PDF tools with no-clobber publication and explicit document preservation.

Coordinates are PDF points, measured from the upper-left corner of an unrotated
page. Page selectors are one-based. Every operation writes a new destination.
"""
from __future__ import annotations
import argparse
import base64
import ctypes
import difflib
import html
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import subprocess
import sys
import tempfile
import fitz

TOOLS = {
    'document-analysis':'Análise financeira e jurídica',
    'conversion-audit':'Auditar conversão Office',
    'accessibility-inspect':'Inspecionar estrutura acessível', 'accessibility-remediate':'Corrigir estrutura acessível',
    'signature-request-prepare':'Preparar solicitação de assinatura', 'signature-request-send':'Enviar solicitação de assinatura',
    'signature-request-status':'Consultar solicitação de assinatura',
    'signature-request-download':'Baixar PDF de solicitação concluída',
    'content-inspect':'Inspecionar conteúdo original', 'content-apply':'Editar conteúdo original',
    'ocr-review':'Revisar reconhecimento', 'ocr-apply':'Aplicar revisão OCR',
    'print-preflight':'Diagnóstico de impressão', 'print-prepare':'Preparar corte e sangria',
    'pdfx':'Preparar PDF/X-3', 'bates':'Numeração Bates', 'stamp':'Carimbo personalizado',
    'measure':'Medir com escala', 'dossier':'Conjunto com índice navegável',
    'merge':'Juntar PDF', 'split':'Dividir PDF', 'compress':'Comprimir PDF',
    'word':'PDF para Word', 'powerpoint':'PDF para PowerPoint', 'excel':'PDF para Excel',
    'office':'Office para PDF', 'text':'Adicionar texto', 'edit':'Editar texto',
    'image':'Inserir imagem', 'shape':'Desenhar forma', 'jpg':'PDF para JPG', 'png':'PDF para PNG',
    'odt':'ODT para PDF', 'txt':'TXT para PDF', 'rtf':'RTF para PDF', 'epub':'EPUB para PDF', 'csv':'CSV para PDF',
    'flatten':'Achatar PDF', 'delete-pages':'Excluir páginas', 'extract-pages':'Extrair páginas',
    'images':'Imagens para PDF', 'signature':'Assinatura visual', 'watermark':'Marca d’água',
    'rotate':'Rodar PDF', 'html':'HTML para PDF', 'unlock':'Desbloquear PDF',
    'protect':'Proteger PDF', 'organize':'Organizar PDF', 'pdfa':'PDF para PDF/A',
    'repair':'Reparar PDF', 'numbers':'Números de página', 'ocr':'OCR PDF',
    'compare':'Comparar texto', 'compare-visual':'Comparar visualmente',
    'privacy-review':'Revisar dados pessoais',
    'redact':'Remover conteúdo', 'crop':'Recortar PDF', 'forms':'Inspecionar formulários',
    'form-create':'Criar formulários', 'form-fill':'Preencher formulários', 'form-detect':'Detectar campos',
    'blank':'Novo PDF em branco', 'properties-inspect':'Propriedades e privacidade',
    'properties-edit':'Editar propriedades', 'visual-copy':'Gerar cópia visual',
    'layout-extract':'Extrair blocos de layout', 'translate-layout':'Aplicar tradução ao layout',
    'digital-sign':'Assinatura digital', 'verify-signatures':'Verificar assinaturas', 'validate-pdfa':'Validar PDF/A', 'validate-pdfua':'Validar PDF/UA',
    'markdown':'PDF para Markdown', 'workflow':'Executar fluxo', 'ocr-page':'Reconhecer imagem de página'
}
ALIASES = {'edit_text':'edit', 'form_create':'form-create', 'form_fill':'form-fill', 'compare_visual':'compare-visual','delete_pages':'delete-pages','extract_pages':'extract-pages','delete':'delete-pages','extract':'extract-pages'}
PDF_OPERATIONS = {'digital-sign','merge','compress','office','text','edit','image','shape','images','signature','watermark','rotate','html','unlock','protect','organize','pdfa','repair','numbers','ocr','redact','crop','form-create','form-fill','translate-layout','odt','rtf','txt','epub','csv','flatten','delete-pages','extract-pages'}
PDF_OPERATIONS.update({'properties-edit','visual-copy','content-apply','ocr-apply','print-prepare','pdfx','bates','stamp','dossier','accessibility-remediate'})
MULTI_INPUT = {'document-analysis','merge','images','compare','compare-visual','organize','dossier','conversion-audit'}
DIRECTORY_OUTPUT = {'split','jpg','png','conversion-audit'}


def open_pdf(path, password=''):
    doc = fitz.open(path)
    if doc.needs_pass and not doc.authenticate(password):
        doc.close()
        raise ValueError('Senha necessária ou incorreta.')
    return doc


def save(doc, output, **kwargs):
    _separate_page_aliases(doc)
    options = dict(garbage=4, deflate=True, encryption=fitz.PDF_ENCRYPT_KEEP)
    options.update(kwargs)
    doc.save(str(output), **options)


def number(value, name, minimum=None, maximum=None):
    if isinstance(value,bool): raise ValueError(f'{name}: informe um número, não um booleano.')
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'{name}: informe um número válido.') from None
    if not math.isfinite(result) or (minimum is not None and result < minimum) or (maximum is not None and result > maximum):
        raise ValueError(f'{name}: valor fora do intervalo permitido.')
    return result


def integer(value,name,minimum=None,maximum=None):
    result=number(value,name,minimum,maximum)
    if not result.is_integer(): raise ValueError(f'{name}: informe um número inteiro.')
    return int(result)


def _separate_page_aliases(doc):
    """Duplicated page-tree references must not share later mutations."""
    indices=[]; seen=set(); initial=len(doc)
    xrefs=[doc[index].xref for index in range(initial)]
    if len(set(xrefs)) == initial:
        return
    # MuPDF selects by page object, so aliases can also move destinations to a
    # different occurrence and discard the AcroForm dictionary. Keep logical
    # destinations and the complete form tree while separating this same set
    # of pages; no original page is removed by this normalization.
    def target_page(xref,detail):
        local=(doc.xref_get_key(xref,'Dest')[0] != 'null'
               or doc.xref_get_key(xref,'A/S') == ('name','/GoTo'))
        if not local:
            return None
        page=detail.get('page',-1)
        # MuPDF represents explicit /XYZ destinations containing null values
        # as LINK_NAMED with a one-based page string, despite their raw /GoTo.
        if detail.get('kind') == fitz.LINK_NAMED and isinstance(page,str) and page.isdecimal():
            page=int(page)-1
        if isinstance(page,int) and 0 <= page < initial:
            return page
        raise ValueError('O destino interno de uma página repetida não pôde ser resolvido sem ambiguidade.')

    links=[]
    for index in range(initial):
        page=doc[index]
        details={item['xref']:item for item in page.get_links()}
        links.append([(xref,doc.xref_object(xref),target_page(xref,details.get(xref,{})))
                      for xref,kind,_ in page.annot_xrefs() if kind == fitz.PDF_ANNOT_LINK])
    outline=[(entry[3]['xref'],doc.xref_object(entry[3]['xref']),target_page(entry[3]['xref'],entry[3]))
             for entry in doc.get_toc(simple=False)]
    outline_kind,outline_value=doc.xref_get_key(doc.pdf_catalog(),'Outlines')
    outline_root=int(outline_value.split()[0]) if outline_kind == 'xref' else None
    outline_root_value=doc.xref_object(outline_root) if outline_root else None
    copied_indices=set()
    for index in range(initial):
        xref=doc[index].xref
        if xref not in seen:
            indices.append(index); seen.add(xref); continue
        widget_count=sum(1 for _ in doc[index].widgets())
        with fitz.open() as copy:
            # insert_pdf reconstructs links from a reduced API description,
            # dropping appearance, flags and accessibility attributes. Copy
            # their complete dictionaries below, within the same document.
            copy.insert_pdf(doc,from_page=index,to_page=index,links=False,annots=True,widgets=True)
            if sum(1 for _ in copy[0].widgets()) != widget_count:
                raise ValueError('As páginas repetidas possuem campos sem uma árvore de formulário copiável. Repare a estrutura antes de editar uma cópia.')
            doc.insert_pdf(copy,links=False,annots=True,widgets=True)
        indices.append(len(doc)-1)
        copied_indices.add(index)
    catalog=doc.pdf_catalog()
    catalog_value=doc.xref_object(catalog)
    doc.select(indices)
    # select also removes catalog entries outside its reduced allowlist.
    # Keep them (including the complete form tree after widget cloning), while
    # retaining the page-tree reference produced by the actual selection.
    pages_kind,pages_value=doc.xref_get_key(doc.pdf_catalog(),'Pages')
    if pages_kind != 'xref':
        raise ValueError('Não foi possível preservar a árvore das páginas repetidas.')
    doc.update_object(doc.pdf_catalog(),catalog_value)
    doc.xref_set_key(doc.pdf_catalog(),'Pages',pages_value)
    def retarget(xref,target):
        if target is None or xrefs[target] == doc[target].xref:
            return
        key='Dest'
        kind,value=doc.xref_get_key(xref,key)
        action=None
        if kind == 'null':
            key='A/D'
            action_kind,action=doc.xref_get_key(xref,'A')
            if action_kind == 'xref':
                action=doc.xref_object(int(action.split()[0]))
            elif action_kind != 'dict':
                raise ValueError('Não foi possível preservar o destino de uma página repetida.')
            kind,value=doc.xref_get_key(xref,key)
        if kind == 'xref':
            value=doc.xref_object(int(value.split()[0])); kind='array' if value.lstrip().startswith('[') else kind
        match=re.match(r'^\[\s*(?:\d+\s+\d+\s+R|\d+)(?=[\s/\]])',value) if kind == 'array' else None
        if not match:
            raise ValueError('O destino nomeado ou não explícito de uma página repetida requer revisão antes da edição.')
        # Preserve /XYZ, /Fit*, null coordinates and every other dictionary
        # entry. Inline an indirect action first so a shared action is not
        # mutated through another link or outline entry.
        if action is not None:
            doc.xref_set_key(xref,'A',action)
        doc.xref_set_key(xref,key,f'[{doc[target].xref} 0 R'+value[match.end():])

    for index,records in enumerate(links):
        page=doc[index]; added=[]
        for xref,raw,target in records:
            if index in copied_indices:
                xref=doc.get_new_xref()
                added.append(xref)
            doc.update_object(xref,raw)
            if index in copied_indices:
                if doc.xref_get_key(xref,'P')[0] != 'null':
                    doc.xref_set_key(xref,'P',f'{page.xref} 0 R')
            retarget(xref,target)
        if added:
            kind,value=doc.xref_get_key(page.xref,'Annots')
            if kind == 'null': value='[]'
            elif kind == 'xref': value=doc.xref_object(int(value.split()[0]))
            if not value.strip().startswith('[') or not value.strip().endswith(']'):
                raise ValueError('Não foi possível preservar as anotações de uma página repetida.')
            doc.xref_set_key(page.xref,'Annots',value.rstrip()[:-1]+' '+ ' '.join(f'{xref} 0 R' for xref in added)+']')
    # Restore raw outline objects rather than rebuilding the reduced get_toc
    # representation, which omits /Lang, /SE and arbitrary action metadata.
    if outline_root:
        doc.update_object(outline_root,outline_root_value)
        doc.xref_set_key(doc.pdf_catalog(),'Outlines',outline_value)
    for xref,raw,target in outline:
        doc.update_object(xref,raw)
        retarget(xref,target)


def _select_independent_pages(doc, pages):
    """Clone repeated pages before select() can detach their form widgets.

    Page-tree aliases cannot represent independent annotations or form fields.
    Copying after select() is too late: MuPDF may already remove the duplicate
    widget reference while rebuilding the AcroForm tree.
    """
    chosen, seen = [], set()
    for index in pages:
        if index not in seen:
            chosen.append(index); seen.add(index)
        else:
            internal_links = [link for link in doc[index].get_links() if link.get('kind') == fitz.LINK_GOTO and link.get('page', -1) >= 0]
            with fitz.open() as duplicate:
                duplicate.insert_pdf(doc, from_page=index, to_page=index, links=True, annots=True, widgets=True)
                doc.insert_pdf(duplicate, links=True, annots=True, widgets=True)
            copied = doc[-1]
            # A one-page intermediate omits links targeting other source pages.
            # Reattach them in the original page tree, before select remaps it.
            for link in list(copied.get_links()):
                if link.get('kind') == fitz.LINK_GOTO:
                    copied.delete_link(link)
            for link in internal_links:
                copied.insert_link({key: value for key, value in link.items() if key not in ('xref', 'id')})
            chosen.append(len(doc) - 1)
    doc.select(chosen)


def color(value, default=(0.2, 0.2, 0.25)):
    if value is None:
        return default
    if isinstance(value, str):
        value = value.removeprefix('#')
        if not re.fullmatch(r'[0-9a-fA-F]{6}', value):
            raise ValueError('Cor inválida; use #RRGGBB.')
        return tuple(int(value[i:i+2],16)/255 for i in (0,2,4))
    if not isinstance(value,(list,tuple)) or len(value) != 3:
        raise ValueError('Cor inválida.')
    return tuple(number(v,'Cor',0,1) for v in value)


def parse_pages(selector, count, allow_duplicates=False):
    if selector is None or str(selector).strip() in ('','all','*'):
        return list(range(count))
    result = []
    tokens = selector if isinstance(selector,list) else str(selector).split(',')
    for token in tokens:
        value = str(token).strip()
        match = re.fullmatch(r'(\d+)(?:\s*-\s*(\d+))?',value)
        if not match:
            raise ValueError('Páginas inválidas. Use, por exemplo, 1,3-5.')
        first = int(match[1]); last = int(match[2] or first)
        for page in range(first,last+(1 if last >= first else -1),1 if last >= first else -1):
            if page < 1 or page > count:
                raise ValueError(f'Página {page} fora do documento ({count} páginas).')
            if allow_duplicates or page-1 not in result:
                result.append(page-1)
    if not result:
        raise ValueError('Selecione ao menos uma página.')
    return result


def _area(rect):
    return max(0,rect.width)*max(0,rect.height)


def _boolean(value):
    if isinstance(value,bool): return value
    if value in (0,1): return bool(value)
    if isinstance(value,str):
        normalized=value.strip().lower()
        if normalized in ('true','yes','on','1'): return True
        if normalized in ('false','no','off','0',''): return False
    raise ValueError('Valor de caixa de seleção inválido; use true ou false.')


def _page_bounds(page):
    return page.rect * page.derotation_matrix


def rectangle(options, page, default=None):
    bounds = _page_bounds(page)
    if 'rect' in options:
        values = options['rect']
        if not isinstance(values,(list,tuple)) or len(values) != 4:
            raise ValueError('rect deve conter [x0,y0,x1,y1].')
        rect = fitz.Rect([number(v,'Coordenada') for v in values])
    elif any(key in options for key in ('x','y','width','height')):
        x = number(options.get('x',36),'x'); y = number(options.get('y',72),'y')
        rect = fitz.Rect(x,y,x+number(options.get('width',200),'Largura',1),y+number(options.get('height',80),'Altura',1))
    else:
        rect = fitz.Rect(default or [36,72,min(236,bounds.width-36),min(152,bounds.height-36)])
    if rect.is_empty or rect.is_infinite or not bounds.contains(rect):
        raise ValueError('A área deve estar inteiramente dentro da página e ter tamanho positivo.')
    return rect


def _encrypted_output(doc, password):
    # New documents cannot use ENCRYPT_KEEP because they have no source crypt dict.
    if doc.metadata.get('encryption'):
        if not password:
            raise ValueError('Informe a senha para preservar a proteção da cópia.')
        return dict(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password,
                    owner_pw=secrets.token_urlsafe(24), permissions=doc.permissions)
    return {}


def _publish(payload, output):
    """Publish complete output without ever replacing a concurrently created path."""
    if payload.is_file():
        os.link(payload, output)  # atomic EEXIST on destination, including symlinks
        payload.unlink()
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        rename = libc.renamex_np
        rename.argtypes = [ctypes.c_char_p,ctypes.c_char_p,ctypes.c_uint]
        status = rename(os.fsencode(payload),os.fsencode(output),4)  # RENAME_EXCL
    elif sys.platform.startswith('linux') and hasattr(libc,'renameat2'):
        rename = libc.renameat2
        rename.argtypes = [ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
        status = rename(-100,os.fsencode(payload),-100,os.fsencode(output),1)  # RENAME_NOREPLACE
    else:
        raise RuntimeError('Publicação atômica de diretórios exige macOS ou Linux compatível.')
    if status:
        error = ctypes.get_errno()
        raise OSError(error,os.strerror(error),str(output))


def _external(command, timeout=180, allowed_returncodes=(0,)):
    """Own the group through cleanup, including descendants after a normal exit."""
    from owned_process import OwnedProcess
    from runtime_lease import inherited_fds
    import locale
    try:
        child = OwnedProcess([str(v) for v in command], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                             pass_fds=inherited_fds())
    except FileNotFoundError:
        raise RuntimeError(f'Dependência indisponível: {command[0]}. Execute o instalador completo.') from None
    stdout, stderr = child.communicate(timeout)
    # Match subprocess text=True, including universal newlines, only after the
    # leader and owned group have been cleaned up. Decode failures cannot orphan it.
    encoding = locale.getpreferredencoding(False)
    stdout = stdout.decode(encoding).replace('\r\n', '\n').replace('\r', '\n')
    stderr = stderr.decode(encoding).replace('\r\n', '\n').replace('\r', '\n')
    result = subprocess.CompletedProcess(command, child.returncode, stdout, stderr)
    if result.returncode not in allowed_returncodes:
        message = (result.stderr or result.stdout).strip()[-2500:]
        raise RuntimeError(f'{Path(command[0]).name} falhou ({result.returncode}): {message}')
    return result


def run(operation, inputs, output, options=None):
    options = {} if options is None else options
    if not isinstance(options,dict):
        raise ValueError('As opções devem ser um objeto JSON.')
    if not isinstance(operation,str): raise ValueError('Informe uma operação válida.')
    operation = ALIASES.get(operation,operation)
    if operation == 'compare' and options.get('mode') == 'visual': operation = 'compare-visual'
    if operation == 'jpg' and options.get('format') == 'png': operation = 'png'
    if operation not in TOOLS: raise ValueError('Operação desconhecida: '+str(operation))
    if inputs is None or isinstance(inputs,(str,Path)): raise ValueError('As entradas devem ser uma lista de arquivos.')
    inputs = [str(path) for path in inputs]
    if operation=='blank':
        if inputs: raise ValueError('Crie o documento em branco sem arquivos de origem.')
    elif not inputs: raise ValueError('Selecione ao menos um arquivo.')
    if operation!='blank' and operation not in MULTI_INPUT | {'workflow'} and len(inputs) != 1:
        raise ValueError('Esta operação aceita um arquivo por vez.')
    if operation in ('compare','compare-visual') and len(inputs) != 2:
        raise ValueError('Selecione dois PDFs para comparar.')
    if operation == 'conversion-audit' and len(inputs) != 2:
        raise ValueError('Selecione o PDF original e o documento Office convertido, nessa ordem.')
    requested = Path(output).expanduser().absolute()
    output = requested.parent.resolve() / requested.name
    if os.path.lexists(output) or any(output.resolve() == Path(p).expanduser().resolve() for p in inputs if not p.startswith(('https://','http://'))):
        raise ValueError('O destino já existe. Escolha um novo nome para preservar os arquivos.')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.pdf-output-',dir=output.parent) as temporary:
        payload = Path(temporary)/output.name
        _execute(operation,inputs,payload,options)
        if not payload.exists(): raise RuntimeError('A operação não produziu o arquivo esperado.')
        if payload.is_file():
            with payload.open('rb') as handle: os.fsync(handle.fileno())
        try: _publish(payload,output)
        except FileExistsError:
            raise ValueError('Outro processo criou o destino. Nenhum arquivo foi substituído.') from None
    return str(output)


def _execute(operation, inputs, output, options):
    if operation == 'privacy-review' or (operation == 'redact' and 'privacy_selection' in options):
        from privacy_review import process
        return process(operation,inputs[0],output,options)
    if operation == 'document-analysis':
        from document_analysis import analyze
        return analyze(inputs, output, options)
    if operation=='blank':
        from document_properties import blank
        return blank(output,options)
    if operation in ('properties-inspect','properties-edit','visual-copy'):
        from document_properties import properties
        return properties(operation,inputs[0],output,options)
    if operation in ('layout-extract','translate-layout'):
        # Hash and parse the same bounded immutable byte snapshot. Reopening a
        # mutable path after hashing could otherwise bind the plan to one PDF
        # while translating another, including changes outside the text boxes.
        from pdf_content import _source
        doc,digest=_source(inputs[0],options)
        try:
            if operation == 'layout-extract':
                pages=parse_pages(options.get('pages'),len(doc))
                output.write_text(json.dumps(_layout(doc,pages,digest),ensure_ascii=False,indent=2),encoding='utf-8')
            else:
                _separate_page_aliases(doc)
                _translate_layout(doc,options,digest);save(doc,output)
        finally: doc.close()
        return
    if operation == 'conversion-audit':
        from document_layout import conversion_audit
        conversion_audit(inputs[0],inputs[1],output,options)
        return
    if operation in ('accessibility-inspect','accessibility-remediate'):
        from pdf_accessibility import inspect_pdf, remediate_pdf
        (inspect_pdf if operation == 'accessibility-inspect' else remediate_pdf)(inputs[0],output,options)
        return
    if operation in ('signature-request-prepare','signature-request-send','signature-request-status','signature-request-download'):
        from signature_requests import prepare_request, send_request, request_status, download_request
        {'signature-request-prepare':prepare_request,'signature-request-send':send_request,
         'signature-request-status':request_status,'signature-request-download':download_request}[operation](inputs[0],output,options)
        return
    if operation in ('content-inspect','content-apply','ocr-review','ocr-apply'):
        from pdf_content import inspect_pdf, apply_edits, review_ocr, apply_ocr
        {'content-inspect':inspect_pdf,'content-apply':apply_edits,
         'ocr-review':review_ocr,'ocr-apply':apply_ocr}[operation](inputs[0],output,options)
        return
    if operation in ('print-preflight','print-prepare','pdfx','bates','stamp','measure','dossier'):
        import print_legal
        callback = {'print-preflight':print_legal.preflight,'print-prepare':print_legal.prepare_print,
                    'pdfx':print_legal.pdfx,'bates':print_legal.bates,'stamp':print_legal.stamp,
                    'measure':print_legal.measure,'dossier':print_legal.dossier}[operation]
        callback(inputs if operation == 'dossier' else inputs[0],output,options)
        return
    if operation == 'ocr-page':
        from ocr_page import recognize
        recognize(inputs[0],output,options,_external)
        return
    if operation in ('digital-sign','verify-signatures'):
        from pdf_signatures import sign_pdf, verify_pdf
        (sign_pdf if operation=='digital-sign' else verify_pdf)(inputs[0],output,options)
        return
    if operation in ('validate-pdfa','validate-pdfua'):
        from pdf_standards import validate_pdf
        validate_pdf(inputs[0],output,options,standard='pdfa' if operation=='validate-pdfa' else 'pdfua')
        return
    password = options.get('password','')
    if operation=='organize' and len(inputs)==1 and 'input_passwords' in options:
        credentials=options['input_passwords']
        if not isinstance(credentials,list) or len(credentials)!=1 or not isinstance(credentials[0],str): raise ValueError('input_passwords deve conter uma senha por arquivo de entrada.')
        password=credentials[0]
    if not isinstance(password,str): raise ValueError('A senha deve ser uma string.')
    if operation == 'workflow':
        from workflow_batch import execute as execute_workflow
        execute_workflow(inputs, output, options, run=run, tools=TOOLS, pdf_operations=PDF_OPERATIONS)
        return
    if operation == 'txt':
        _text_file_pdf(inputs[0],output,options); return
    if operation == 'epub':
        width,height,margin = _paper_geometry(options)
        fontsize = number(options.get('font_size',11),'Tamanho da fonte',4,72)
        with fitz.open(inputs[0],filetype='epub') as book:
            if not book.is_reflowable: raise ValueError('Selecione um EPUB válido e sem DRM.')
            book.layout(width=width-2*margin,height=height-2*margin,fontsize=fontsize)
            with fitz.open('pdf',book.convert_to_pdf()) as converted, fitz.open() as result:
                for i in range(len(converted)):
                    page=result.new_page(width=width,height=height)
                    page.show_pdf_page(page.rect+(margin,margin,-margin,-margin),converted,i)
                if not len(result): raise ValueError('O EPUB não contém páginas convertíveis.')
                save(result,output)
        return
    if operation in ('office','odt','rtf','csv'):
        executable = shutil.which('soffice') or '/Applications/LibreOffice.app/Contents/MacOS/soffice'
        with tempfile.TemporaryDirectory() as tmp:
            source = inputs[0]
            if operation == 'csv' or Path(source).suffix.lower() == '.csv':
                source = str(_csv_workbook(source,Path(tmp)/'source.xlsx',options))
                options = dict(options); options.setdefault('fit_width',True)
            if Path(source).suffix.lower()=='.xls' and (options.get('fit_width') or options.get('landscape') or options.get('orientation')):
                # Legacy XLS cannot be edited by openpyxl. Convert a private copy
                # first, then use the same page-setup path as modern workbooks.
                _external([executable,'-env:UserInstallation='+(Path(tmp)/'profile').as_uri(),'--headless','--convert-to','xlsx','--outdir',tmp,source])
                converted=Path(tmp)/(Path(source).stem+'.xlsx')
                if not converted.is_file(): raise RuntimeError('LibreOffice não conseguiu preparar a planilha XLS para ajustar a página.')
                source=str(converted)
            if Path(source).suffix.lower() == '.xlsx' and (options.get('fit_width') or options.get('landscape') or options.get('orientation')):
                from openpyxl import load_workbook
                book = load_workbook(source)
                for sheet in book:
                    sheet.page_setup.orientation = 'landscape' if options.get('landscape') or options.get('orientation') == 'landscape' else 'portrait'
                    if options.get('fit_width'):
                        sheet.sheet_properties.pageSetUpPr.fitToPage = True
                        sheet.page_setup.fitToWidth = 1; sheet.page_setup.fitToHeight = 0
                source = str(Path(tmp)/'input.xlsx'); book.save(source); book.close()
            _external([executable,'-env:UserInstallation='+(Path(tmp)/'profile').as_uri(),'--headless','--convert-to','pdf','--outdir',tmp,source])
            generated = Path(tmp)/(Path(source).stem+'.pdf')
            if not generated.exists(): raise RuntimeError('LibreOffice não produziu um PDF.')
            with fitz.open(generated) as doc:
                if len(doc) == 0: raise RuntimeError('LibreOffice produziu um documento vazio.')
            shutil.copyfile(generated,output)
        return
    if operation in ('ocr','pdfa'):
        from archive_output import convert
        convert(operation, inputs[0], output, options, password, execute=_external)
        return
    if operation == 'html':
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('PDF_CHROMIUM_EXECUTABLE') or None)
            try:
                page = browser.new_page()
                if inputs[0].startswith(('https://','http://')):
                    page.goto(inputs[0],wait_until='networkidle',timeout=60000)
                else:
                    page.set_content(Path(inputs[0]).read_text(encoding='utf-8'),wait_until='networkidle',timeout=60000)
                page.pdf(path=str(output),format=options.get('paper','A4'),print_background=True,landscape=bool(options.get('landscape',False)))
            finally: browser.close()
        return
    if operation in ('merge','images') or (operation=='organize' and len(inputs)>1):
        protection = {}
        input_passwords=options.get('input_passwords',[password]*len(inputs))
        if not isinstance(input_passwords,list) or len(input_passwords)!=len(inputs) or any(not isinstance(value,str) for value in input_passwords):
            raise ValueError('input_passwords deve conter uma senha por arquivo de entrada, na mesma ordem.')
        output_password=options.get('output_password'); protected_passwords=set()
        if output_password is not None and (not isinstance(output_password,str) or not 8<=len(output_password)<=40):
            raise ValueError('A senha do resultado deve conter de 8 a 40 caracteres.')
        with fitz.open() as result:
            for index,path in enumerate(inputs):
                source_password=input_passwords[index]
                with open_pdf(path,source_password) as source:
                    source_protection = _encrypted_output(source,source_password) if source.is_pdf else {}
                    if source_protection:
                        protected_passwords.add(source_password)
                        if len(protected_passwords)>1 and output_password is None:
                            raise ValueError('Os PDFs usam senhas diferentes. Defina output_password para proteger o resultado.')
                        if output_password is not None: source_protection['user_pw']=output_password
                    if source_protection:
                        if protection: source_protection['permissions'] &= protection['permissions']
                        protection = source_protection
                    if operation == 'images':
                        with fitz.open('pdf',source.convert_to_pdf()) as converted:
                            for i in range(len(converted)):
                                if any(k in options for k in ('paper','margin','landscape','orientation')):
                                    width,height = fitz.paper_size(options.get('paper','a4'))
                                    if width <= 0 or height <= 0: raise ValueError('Papel desconhecido.')
                                    if options.get('landscape') or options.get('orientation') == 'landscape': width,height = height,width
                                    page = result.new_page(width=width,height=height)
                                    margin = number(options.get('margin',20),'Margem',0,min(width,height)/3)
                                    page.show_pdf_page(page.rect+(margin,margin,-margin,-margin),converted,i)
                                else: result.insert_pdf(converted,from_page=i,to_page=i)
                    else: result.insert_pdf(source)
            if not len(result): raise ValueError('Nenhuma página encontrada.')
            if operation=='organize':
                if not options.get('pages'): raise ValueError('Informe a nova ordem das páginas concatenadas.')
                _select_independent_pages(result, parse_pages(options['pages'],len(result),allow_duplicates=True))
            if output_password and not protection:
                protection=dict(encryption=fitz.PDF_ENCRYPT_AES_256,user_pw=output_password,owner_pw=secrets.token_urlsafe(24))
            save(result,output,**protection)
        return
    with open_pdf(inputs[0],password) as doc:
        if not doc.is_pdf or not len(doc): raise ValueError('Selecione um PDF com ao menos uma página.')
        if operation in PDF_OPERATIONS: _separate_page_aliases(doc)
        pages = parse_pages(options.get('pages'),len(doc),allow_duplicates=operation in ('organize','extract-pages'))
        if operation == 'split':
            output.mkdir()
            groups = options.get('groups')
            if groups is not None and (not isinstance(groups,list) or not groups or any(not str(group).strip() for group in groups)):
                raise ValueError('Os grupos devem ser uma lista não vazia de intervalos de páginas.')
            selected_groups = [parse_pages(group,len(doc),allow_duplicates=True) for group in groups] if groups else [[p] for p in pages]
            for i, group in enumerate(selected_groups):
                with fitz.open() as part:
                    for p in group: part.insert_pdf(doc,from_page=p,to_page=p)
                    save(part,output/f'parte-{i+1:04}.pdf',**_encrypted_output(doc,password))
        elif operation in ('jpg','png'):
            _raster_export(doc,pages,output,operation,options)
        elif operation == 'form-detect':
            output.write_text(json.dumps(_detect_forms_report(doc,pages,options),ensure_ascii=False,indent=2),encoding='utf-8')
        elif operation == 'forms':
            content = _form_records(doc,pages)
            output.write_text(json.dumps(content,ensure_ascii=False,indent=2),encoding='utf-8')
        elif operation == 'markdown':
            _markdown(doc,pages,output,options)
        elif operation in ('compare','compare-visual'):
            with open_pdf(inputs[1],options.get('second_password',password)) as other:
                if operation == 'compare-visual': _visual_compare(doc,other,output)
                else:
                    first = ''.join(p.get_text() for p in doc).splitlines(True)
                    second = ''.join(p.get_text() for p in other).splitlines(True)
                    diff = ''.join(difflib.unified_diff(first,second,fromfile=Path(inputs[0]).name,tofile=Path(inputs[1]).name))
                    output.write_text(diff or 'Nenhuma diferença textual. Imagens e layout não foram comparados.\n',encoding='utf-8')
        elif operation == 'word': _word(doc,pages,output,options)
        elif operation == 'powerpoint': _powerpoint(doc,pages,output,options)
        elif operation == 'excel': _excel(doc,pages,output,options)
        elif operation == 'flatten':
            if pages != list(range(len(doc))): raise ValueError('Achatar PDF aplica-se ao documento inteiro; remova a seleção de páginas.')
            annotations=_boolean(options.get('annotations',True)); widgets=_boolean(options.get('widgets',True))
            if not annotations and not widgets: raise ValueError('Selecione anotações ou formulários para achatar.')
            doc.bake(annots=annotations,widgets=widgets); save(doc,output)
        elif operation in ('delete-pages','extract-pages'):
            if not options.get('pages'): raise ValueError('Informe as páginas que deseja excluir ou extrair.')
            omitted=set(pages)
            selected=[p for p in range(len(doc)) if p not in omitted] if operation=='delete-pages' else pages
            if not selected: raise ValueError('Não é possível excluir todas as páginas.')
            _select_independent_pages(doc, selected); save(doc,output)
        elif operation == 'organize':
            if not options.get('pages'): raise ValueError('Informe a nova ordem das páginas.')
            _select_independent_pages(doc, pages)
            secret=options.get('output_password')
            if secret is not None:
                if not isinstance(secret,str) or not 8<=len(secret)<=40: raise ValueError('A senha do resultado deve conter de 8 a 40 caracteres.')
                save(doc,output,encryption=fitz.PDF_ENCRYPT_AES_256,user_pw=secret,owner_pw=secrets.token_urlsafe(24),permissions=doc.permissions)
            else: save(doc,output)
        elif operation == 'form-create':
            _create_forms(doc,options); save(doc,output)
        elif operation == 'form-fill':
            _fill_forms(doc,options); save(doc,output)
        elif operation in PDF_OPERATIONS:
            modification_audit = _modify(doc,pages,operation,options)
            kwargs = {}
            if operation == 'protect':
                secret = options.get('new_password','')
                if not isinstance(secret,str) or not 8 <= len(secret) <= 40: raise ValueError('Use uma senha de 8 a 40 caracteres.')
                kwargs = dict(encryption=fitz.PDF_ENCRYPT_AES_256,owner_pw=secrets.token_urlsafe(24),user_pw=secret)
            elif operation == 'unlock': kwargs['encryption'] = fitz.PDF_ENCRYPT_NONE
            save(doc,output,**kwargs)
            if operation == 'redact':
                from pdf_redaction import verify_saved
                verify_saved(output, password, modification_audit)
        else: raise ValueError('Operação não implementada: '+operation)


def _paper_geometry(options):
    width,height=fitz.paper_size(str(options.get('paper','a4')).lower())
    if width<=0 or height<=0: raise ValueError('Tamanho de papel desconhecido.')
    if options.get('landscape') or options.get('orientation')=='landscape': width,height=height,width
    margin=number(options.get('margin',36),'Margem',0,min(width,height)/3)
    return width,height,margin


def _text_file_pdf(source,output,options):
    encoding=str(options.get('encoding','utf-8-sig'))
    try: text=Path(source).read_text(encoding=encoding,errors='strict')
    except (UnicodeError,LookupError) as exc:
        raise ValueError(f'Não foi possível ler o texto como {encoding}. Selecione a codificação correta.') from exc
    width,height,margin=_paper_geometry(options)
    fontsize=number(options.get('font_size',11),'Tamanho da fonte',4,72)
    # Story ignores overflow-wrap for unbroken tokens. Invisible break opportunities
    # preserve ASCII token content while preventing URLs/identifiers from clipping.
    measure=fitz.Font(fontname='helv'); available=width-2*margin
    def soft_break(match):
        token=match.group()
        if token.isascii() and measure.text_length(token,fontsize=fontsize)>available*0.85:
            return '\u200b'.join(token)
        return token
    flow_text=re.sub(r'\S+',soft_break,text)
    # Escape source HTML and preserve line boundaries while allowing long lines to wrap.
    content='<html><body>'+''.join('<p>'+html.escape(line).replace('\t','&nbsp;&nbsp;&nbsp;&nbsp;')+'</p>' if line else '<p>&nbsp;</p>' for line in flow_text.splitlines())+'</body></html>'
    if not text.strip(): content='<html><body><p>&nbsp;</p></body></html>'
    story=fitz.Story(content,user_css=f'body {{font-family:sans-serif;font-size:{fontsize}pt}} p {{margin:0 0 0.3em 0;white-space:pre-wrap;overflow-wrap:anywhere}}')
    bounds=fitz.Rect(0,0,width,height); area=bounds+(margin,margin,-margin,-margin)
    def layout(rect_number,filled):
        if rect_number>=10000: raise ValueError('O texto excede o limite de 10.000 páginas.')
        return bounds,area,None
    writer=fitz.DocumentWriter(str(output))
    try: story.write(writer,layout)
    finally: writer.close()
    # Refuse unsupported over-wide Unicode runs instead of publishing cropped text.
    with fitz.open(output) as rendered:
        for page in rendered:
            bounds=page.rect+(-2,-2,2,2)
            for block in page.get_text('dict',clip=fitz.INFINITE_RECT())['blocks']:
                if block['type']==0 and not bounds.contains(fitz.Rect(block['bbox'])):
                    raise ValueError('Um trecho de texto não cabe na página. Insira quebras de linha, diminua a fonte ou use papel maior; nenhuma cópia foi criada.')


def _csv_workbook(source,output,options):
    import csv
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter
    import textwrap
    import unicodedata
    encoding=str(options.get('encoding','utf-8-sig'))
    delimiter=options.get('delimiter')
    if delimiter is not None and (not isinstance(delimiter,str) or len(delimiter)!=1 or delimiter in ('\n','\r','"')):
        raise ValueError('O separador CSV deve ser um único caractere válido.')
    workbook=Workbook(); sheet=workbook.active; sheet.title='Dados'
    widths={}
    maximum_width=number(options.get('max_column_width',60),'Largura máxima de coluna',12,120)
    def display_width(value):
        return sum(2 if unicodedata.east_asian_width(character) in ('W','F') else 1 for character in value)
    try:
        with Path(source).open('r',encoding=encoding,errors='strict',newline='') as handle:
            sample=handle.read(8192); handle.seek(0)
            if delimiter is None:
                try: dialect=csv.Sniffer().sniff(sample,delimiters=',;\t|')
                except csv.Error: dialect=csv.excel
                reader=csv.reader(handle,dialect)
            else: reader=csv.reader(handle,delimiter=delimiter)
            for row_number,row in enumerate(reader,1):
                if row_number>1048576 or len(row)>16384: raise ValueError('O CSV excede os limites de linhas ou colunas da planilha.')
                sheet.append(row)
                for cell in sheet[row_number]:
                    cell.data_type='s'  # Content never becomes a spreadsheet formula.
                    cell.alignment=Alignment(wrap_text=True,vertical='top')
                    longest=max((display_width(line) for line in str(cell.value or '').splitlines()),default=0)
                    widths[cell.column]=max(widths.get(cell.column,12),min(maximum_width,longest+3))
    except (UnicodeError,LookupError) as exc:
        raise ValueError(f'Não foi possível ler o CSV como {encoding}. Selecione a codificação correta.') from exc
    for column,width in widths.items(): sheet.column_dimensions[get_column_letter(column)].width=width
    for row in sheet.iter_rows():
        lines=1
        for cell in row:
            available=max(1,int(widths.get(cell.column,12))-3)
            required=0
            for line in str(cell.value or '').split('\n'):
                # Keep generous height for wrapped words and double-width Unicode glyphs.
                wrapped=textwrap.wrap(line,width=available,replace_whitespace=False,drop_whitespace=False) or ['']
                required+=sum(max(1,math.ceil(display_width(part)/available)) for part in wrapped)
            lines=max(lines,required)
        height=lines*18+8
        if height>400:
            workbook.close()
            raise ValueError('Uma célula CSV exige mais altura do que a planilha pode exibir. Divida o conteúdo da célula ou aumente max_column_width; nenhuma cópia foi criada.')
        sheet.row_dimensions[row[0].row].height=height
    try: workbook.save(output)
    finally: workbook.close()
    return output


def _raster_export(doc,pages,output,format_name,options):
    output.mkdir(); dpi=integer(options.get('dpi',150),'DPI',36,600)
    if options.get('mode')=='embedded':
        seen=set(); count=0
        for i in pages:
            for item in doc[i].get_images(full=True):
                if item[0] in seen: continue
                seen.add(item[0]); count+=1
                if format_name=='png':
                    pix=fitz.Pixmap(doc,item[0])
                    if pix.colorspace and pix.colorspace.n>3: pix=fitz.Pixmap(fitz.csRGB,pix)
                    if item[1] and not pix.alpha: pix=fitz.Pixmap(pix,fitz.Pixmap(doc,item[1]))
                    pix.save(str(output/f'imagem-{count:04}.png'))
                else:
                    from PIL import Image
                    data=doc.extract_image(item[0])
                    with Image.open(io.BytesIO(data['image'])) as image:
                        image.convert('RGB').save(output/f'imagem-{count:04}.jpg',quality=95)
        if count==0: raise ValueError('Nenhuma imagem incorporada foi encontrada.')
    else:
        alpha=_boolean(options.get('alpha',False)) if format_name=='png' else False
        for i in pages:
            doc[i].get_pixmap(dpi=dpi,alpha=alpha).save(str(output/f'pagina-{i+1:04}.{format_name}'))


def _font(options):
    font_file = options.get('font_file')
    if font_file:
        path = Path(font_file)
        if not path.is_file(): raise ValueError('Arquivo de fonte não encontrado.')
        return 'customfont',str(path)
    font = options.get('font','helv')
    if font not in ('helv','hebo','heit','hebi','tiro','tibo','tiit','tibi','cour','cobo','coit','cobi'):
        raise ValueError('Fonte desconhecida. Escolha Helvetica, Times, Courier ou font_file.')
    return font,None


def _checked_text(value):
    if not isinstance(value,str): raise ValueError('O texto deve ser uma string.')
    if any(ord(character)<32 and character not in '\n\r\t' for character in value):
        raise ValueError('O texto contém caracteres de controle não suportados.')
    return value


def _font_has_text(text,font,fontfile):
    # Standard PDF insertion uses a single-byte encoding even when its Font
    # object has extra glyphs. HTML shaping provides Unicode fallback instead.
    if not fontfile: return all(ord(character)<=255 for character in text)
    measure=fitz.Font(fontfile=fontfile)
    if any(not measure.has_glyph(ord(character)) for character in text if not character.isspace()):
        raise ValueError('A fonte escolhida não contém todos os caracteres. Escolha outra fonte; nenhuma cópia foi criada.')
    return True


def _html_text(page,rect,text,fontsize,ink,minimum=None,opacity=1,align=0,font='helv',line_spacing=1.5):
    """Shape on a disposable page and verify bounds before importing the text."""
    minimum=fontsize if minimum is None else minimum
    family='monospace' if font.startswith('co') else 'serif' if font.startswith('ti') else 'sans-serif'
    weight='bold' if font in ('hebo','hebi','tibo','tibi','cobo','cobi') else 'normal'
    style='italic' if font in ('heit','hebi','tiit','tibi','coit','cobi') else 'normal'
    css_color='#'+''.join(f'{round(component*255):02x}' for component in ink)
    content='<div>'+html.escape(text).replace('\n','<br>').replace('\t','&nbsp;&nbsp;&nbsp;&nbsp;')+'</div>'
    css=f'* {{font-family:{family};font-size:{fontsize}pt;color:{css_color};font-weight:{weight};font-style:{style};margin:0;padding:0;line-height:{line_spacing};text-align:{("left","center","right","justify")[align]}}}'
    with fitz.open() as shaped:
        scratch=shaped.new_page(width=max(1,rect.x1+2),height=max(1,rect.y1+2))
        spare,scale=scratch.insert_htmlbox(rect,content,css=css,scale_low=minimum/fontsize,opacity=opacity)
        if spare<0: raise ValueError('O texto não cabe na área escolhida. Reduza o texto ou a fonte; nenhuma cópia foi criada.')
        for trace in scratch.get_texttrace():
            if any(glyph==0 and not chr(codepoint).isspace() for codepoint,glyph,*_ in trace['chars']):
                raise ValueError('As fontes disponíveis não contêm todos os caracteres; nenhuma cópia foi criada.')
        visible=[]
        for block in scratch.get_text('dict',clip=fitz.INFINITE_RECT())['blocks']:
            if block['type']!=0: continue
            for line in block['lines']:
                for span in line['spans']:
                    if span['text'].strip(): visible.append(fitz.Rect(span['bbox']))
        # MuPDF may report a fit for over-wide unbroken words; reject clipping.
        tolerance=rect+(-1,-1,1,1)
        if text.strip() and (not visible or any(not tolerance.contains(bounds) for bounds in visible)):
            raise ValueError('O texto excede a área disponível; nenhuma cópia foi criada.')
        if text.strip(): page.show_pdf_page(rect,shaped,0,clip=rect,keep_proportion=False)


def _text(page,text,options,operation):
    text=_checked_text(text)
    bounds = _page_bounds(page)
    fontsize = number(options.get('font_size',14),'Tamanho da fonte',4,300)
    opacity = number(options.get('opacity',0.5 if operation=='watermark' else 1),'Opacidade',0,1)
    ink = color(options.get('color'))
    font,fontfile = _font(options)
    standard=_font_has_text(text,font,fontfile)
    margin = number(options.get('margin',36),'Margem',0,min(bounds.width,bounds.height)/2)
    if 'rect' in options or 'width' in options or 'height' in options:
        rect = rectangle(options,page)
        alignment=integer(options.get('align',0),'Alinhamento',0,3)
        if not standard:
            _html_text(page,rect,text,fontsize,ink,opacity=opacity,align=alignment,font=font); return
        remaining = page.insert_textbox(rect,text,fontname=font,fontfile=fontfile,fontsize=fontsize,color=ink,fill_opacity=opacity,align=alignment)
        if remaining < 0: raise ValueError('O texto não cabe na área escolhida. Aumente a área ou diminua a fonte.')
    else:
        measure = fitz.Font(fontfile=fontfile) if fontfile else fitz.Font(fontname=font)
        width = max((measure.text_length(line,fontsize=fontsize) for line in text.splitlines()),default=0)
        position = options.get('position','bottom-left' if operation=='numbers' else 'top-left')
        if position not in ('top-left','top-center','top-right','center','bottom-left','bottom-center','bottom-right'):
            raise ValueError('Posição desconhecida.')
        x = margin if position.endswith('left') else (bounds.width-width)/2 if position.endswith('center') or position=='center' else bounds.width-margin-width
        y = bounds.height-margin if position.startswith('bottom') else bounds.height/2 if position=='center' else margin+fontsize
        x = number(options.get('x',x),'x'); y = number(options.get('y',y),'y')
        if x < 0 or y-fontsize < 0 or x+width > bounds.width or y > bounds.height:
            raise ValueError('O texto não cabe na página. Ajuste posição ou tamanho.')
        if not standard:
            rect=fitz.Rect(x,y-fontsize,min(bounds.width,x+max(width+fontsize,fontsize)),min(bounds.height,y+fontsize*max(1,len(text.splitlines()))*1.6))
            _html_text(page,rect,text,fontsize,ink,opacity=opacity,font=font)
        else:
            # Measure the actual rendered spans, including descenders and multiline
            # baselines. insert_text silently drops lines that cross page bounds.
            with fitz.open() as measured:
                scratch=measured.new_page(width=bounds.width,height=max(bounds.height,y+fontsize*max(2,len(text.splitlines()))*3))
                scratch.insert_text((x,y),text,fontname=font,fontfile=fontfile,fontsize=fontsize,color=ink,fill_opacity=opacity)
                for block in scratch.get_text('dict',clip=fitz.INFINITE_RECT())['blocks']:
                    if block['type']==0 and not bounds.contains(fitz.Rect(block['bbox'])):
                        raise ValueError('O texto não cabe na página. Ajuste posição ou tamanho; nenhuma cópia foi criada.')
            page.insert_text((x,y),text,fontname=font,fontfile=fontfile,fontsize=fontsize,color=ink,fill_opacity=opacity)


def _reject_pending_redactions(page):
    if any(annotation.type[0]==fitz.PDF_ANNOT_REDACT for annotation in (page.annots() or [])):
        raise ValueError('Esta página contém marcações de redação pendentes. Resolva essas marcações antes de editar; nenhuma cópia foi criada.')


def _remove_redacted_interactive(page,rects,term):
    def overlaps(bounds): return any(_area(fitz.Rect(bounds)&rect)>0 for rect in rects)
    def sensitive(value): return bool(term) and str(term).casefold() in str(value or '').casefold()
    for widget in list(page.widgets() or []):
        if overlaps(widget.rect) or sensitive(widget.field_value) or sensitive(widget.field_label):
            page.delete_widget(widget)
    for annotation in list(page.annots() or []):
        if overlaps(annotation.rect) or any(sensitive(value) for value in annotation.info.values()):
            page.delete_annot(annotation)
    for link in page.get_links():
        if overlaps(link['from']) or any(sensitive(link.get(key)) for key in ('uri','file','name')):
            page.delete_link(link)


def _modify(doc,pages,operation,options,*,reviewed_rects=None):
    redaction_audit = None
    if operation == 'redact':
        from pdf_redaction import prepare
        redaction_audit = prepare(doc)
        redaction_audit['rectangles'] = {}
        redaction_audit['term'] = options.get('search', options.get('text', '')) if not options.get('rects') else ''
    if operation == 'compress' and not isinstance(options.get('adaptive_compression', False), bool):
        raise ValueError('A compressão adaptativa deve estar ativa ou inativa.')
    if operation == 'compress' and options.get('adaptive_compression'):
        from adaptive_compression import compress_photos
        compress_photos(doc, pages, number(options.get('image_dpi'),'DPI',36,600),
                        int(number(options.get('quality',80),'Qualidade JPEG',20,95)))
    elif operation == 'compress' and options.get('image_dpi'):
        # Recompress embedded images while preserving vectors, searchable text and widgets.
        from PIL import Image
        from pdf_content import _embedded_image_profile, _replace_image_preserving_order
        dpi = number(options['image_dpi'],'DPI',36,600)
        quality = int(number(options.get('quality',80),'Qualidade JPEG',20,95))
        placements={}; selected=set(pages)
        for index,page in enumerate(doc):
            for item in page.get_images(full=True):
                xref=item[0]
                record=placements.setdefault(xref,dict(page=index,width=0,height=0,masked=False,eligible=True))
                record['masked'] |= bool(item[1])
                record['eligible'] &= index in selected
                for rect in page.get_image_rects(xref):
                    record['width']=max(record['width'],rect.width)
                    record['height']=max(record['height'],rect.height)
        for xref,record in placements.items():
            if record['masked'] or not record['eligible'] or not record['width'] or not record['height']: continue
            # Masks, decode arrays and image-specific rendering intents stay
            # intact. Only uncalibrated RGB/gray samples can be downsampled.
            # extract_image may color-convert ICC samples; keeping that profile
            # on converted samples would incorrectly apply it a second time.
            if any(doc.xref_get_key(xref,key)[0]!='null' for key in ('SMask','Mask','Decode','Intent','Alternates','OPI')) or doc.xref_get_key(xref,'ImageMask')==('bool','true'): continue
            target_w=max(1,math.ceil(record['width']*dpi/72)); target_h=max(1,math.ceil(record['height']*dpi/72))
            try:
                color_space,channels,profile=_embedded_image_profile(doc,xref)
                original_color_space=doc.xref_get_key(xref,'ColorSpace')[1]
                if color_space=='/ICCBased': continue
                if color_space not in ('/DeviceRGB','/DeviceGray') or doc.xref_get_key(xref,'BitsPerComponent')!=('int','8'): continue
                source=doc.extract_image(xref)
                with Image.open(io.BytesIO(source['image'])) as image:
                    # A shared image must retain enough pixels for its largest placement.
                    ratio=max(target_w/image.width,target_h/image.height)
                    if ratio>=1: continue
                    image.thumbnail((math.ceil(image.width*ratio),math.ceil(image.height*ratio)))
                    buffer=io.BytesIO(); image.convert('L' if color_space=='/DeviceGray' else 'RGB').save(buffer,format='JPEG',quality=quality,optimize=True)
                    _replace_image_preserving_order(doc[record['page']],xref,buffer.getvalue())
                    doc.xref_set_key(xref,'ColorSpace',original_color_space)
            except (OSError,ValueError): continue
    matches = 0
    for i in pages:
        page = doc[i]
        if operation == 'rotate':
            degrees = number(options.get('degrees',90),'Rotação')
            if degrees % 90: raise ValueError('A rotação deve ser múltipla de 90 graus.')
            page.set_rotation((page.rotation+int(degrees))%360)
        elif operation in ('text','watermark','numbers'):
            if operation == 'watermark' and options.get('image'):
                _insert_image(page,options,watermark=True)
            else:
                value = options.get('text','PDF')
                if operation == 'numbers':
                    start = integer(options.get('start',1),'Número inicial',0)
                    template = _checked_text(options.get('format','{n}'))
                    if not template.strip(): raise ValueError('Informe um formato de numeração não vazio.')
                    value = template.replace('{n}',str(start+pages.index(i))).replace('{total}',str(len(pages)))
                _text(page,str(value),options,operation)
        elif operation in ('image','signature'): _insert_image(page,options)
        elif operation == 'shape':
            rect = rectangle(options,page)
            drawing = page.new_shape(); kind = options.get('shape','rectangle')
            if kind == 'rectangle': drawing.draw_rect(rect)
            elif kind == 'ellipse': drawing.draw_oval(rect)
            elif kind == 'line': drawing.draw_line(rect.tl,rect.br)
            else: raise ValueError('Escolha rectangle, ellipse ou line.')
            drawing.finish(color=color(options.get('color')),fill=color(options['fill']) if options.get('fill') else None,width=number(options.get('line_width',1),'Espessura',0.1,50),fill_opacity=number(options.get('opacity',1),'Opacidade',0,1),stroke_opacity=number(options.get('opacity',1),'Opacidade',0,1))
            drawing.commit()
        elif operation in ('redact','edit'):
            term = options.get('search',options.get('text',''))
            if operation == 'redact' and reviewed_rects is not None:
                rects = [rectangle({'rect':r},page) for r in reviewed_rects[i]]
            else:
                rects = [rectangle({'rect':r},page) for r in options.get('rects',[])] if operation=='redact' and options.get('rects') else page.search_for(term) if term else []
            if not term and not rects: raise ValueError('Informe o texto ou as áreas a remover.')
            replacement = _checked_text(options.get('replacement',''))
            font,_ = _font(options)
            if operation=='edit' and options.get('font_file'): raise ValueError('Substituição direta usa fontes PDF padrão; use sobreposição para fontes externas.')
            if rects:
                _reject_pending_redactions(page)
                if operation=='redact':
                    from pdf_redaction import record_regions
                    record_regions(doc, redaction_audit, i, rects)
                    _remove_redacted_interactive(page,rects,term)
            # On rotated pages with a nonzero CropBox, MuPDF can paint the
            # fill offset from the text it removes. Keep both operations in
            # the unrotated coordinate system used for the rectangles, then
            # restore the exact orientation before the independent audit.
            rotation = page.rotation if operation=='redact' and rects else 0
            if rotation: page.set_rotation(0)
            try:
                for rect in rects:
                    matches += 1
                    page.add_redact_annot(rect,fill=color(options.get('fill'),(1,1,1) if operation=='edit' else (0,0,0)))
                if rects:
                    if operation=='edit': page.apply_redactions(images=0,graphics=0,text=0)
                    else:
                        page.apply_redactions(images=2, graphics=2, text=0)
                        redaction_audit['rectangles'][i] = [list(rect) for rect in rects]
            finally:
                if rotation: page.set_rotation(rotation)
            if operation=='edit' and replacement:
                for rect in rects:
                    size=number(options.get('font_size',11),'Fonte',4,300)
                    minimum=number(options.get('min_font_size',min(8,size)),'Fonte mínima',4,size)
                    if not _font_has_text(replacement,font,None):
                        _html_text(page,rect,replacement,size,color(options.get('color')),minimum=minimum,font=font)
                        continue
                    fitted=False
                    while size >= minimum:
                        spare=page.insert_textbox(rect,str(replacement),fontname=font,fontsize=size,color=color(options.get('color')))
                        if spare>=0: fitted=True; break
                        size-=0.5
                    if not fitted: raise ValueError('O texto substituto não cabe na área original. Reduza o texto ou ajuste a fonte mínima; nenhuma cópia foi criada.')
        elif operation == 'crop':
            margin = number(options.get('margin',20),'Margem',0)
            rect = rectangle(options,page)+tuple(page.cropbox.tl)*2 if 'rect' in options else page.cropbox+(margin,margin,-margin,-margin)
            if rect.is_empty: raise ValueError('Margem inválida.')
            page.set_cropbox(rect)
    if operation in ('redact','edit') and matches == 0:
        raise ValueError('Nenhuma ocorrência encontrada. Nenhuma cópia foi criada.')
    if operation == 'redact':
        from pdf_redaction import finish
        finish(doc)
        return redaction_audit



def _insert_image(page,options,watermark=False):
    image = options.get('image')
    if not image or not Path(image).is_file(): raise ValueError('Selecione uma imagem válida.')
    rect = rectangle(options,page)
    opacity = number(options.get('opacity',0.35 if watermark else 1),'Opacidade',0,1)
    if opacity < 1:
        from PIL import Image
        with Image.open(image) as source:
            rgba = source.convert('RGBA'); rgba.putalpha(rgba.getchannel('A').point(lambda a:int(a*opacity)))
            buffer = io.BytesIO(); rgba.save(buffer,format='PNG')
            page.insert_image(rect,stream=buffer.getvalue(),keep_proportion=True,overlay=bool(options.get('overlay',True)))
    else: page.insert_image(rect,filename=image,keep_proportion=True,overlay=bool(options.get('overlay',True)))


def _layout(doc,pages,source_sha256):
    blocks=[];text_bytes=0
    for i in pages:
        for j,block in enumerate(doc[i].get_text('dict',sort=True)['blocks']):
            if block['type']!=0: continue
            text='\n'.join(''.join(span['text'] for span in line['spans']) for line in block['lines']).strip()
            if not text: continue
            text_bytes+=len(text.encode('utf-8'))
            if len(blocks)>=100000 or text_bytes>16*1024*1024:
                raise ValueError('A análise excede 100.000 blocos ou 16 MiB de texto. Selecione menos páginas para traduzir.')
            spans=[span for line in block['lines'] for span in line['spans'] if span['text'].strip()]
            if not spans: continue
            ink=spans[0].get('color',0)
            blocks.append(dict(id=f'p{i+1}-b{j}',source_sha256=source_sha256,page=i+1,rect=list(block['bbox']),text=text,font_size=max(span['size'] for span in spans),color=f'#{ink:06x}'))
    return blocks


def _translate_layout(doc,options,source_sha256):
    edits=options.get('edits',[])
    if not isinstance(edits,list) or not 1<=len(edits)<=100000: raise ValueError('Informe de 1 a 100.000 blocos traduzidos.')
    for edit in edits:
        if not isinstance(edit,dict): raise ValueError('Cada bloco traduzido precisa ser um objeto.')
        digest=edit.get('source_sha256')
        if not isinstance(digest,str) or re.fullmatch('[0-9a-f]{64}',digest) is None or digest!=source_sha256:
            raise ValueError('O PDF original mudou ou esta análise não contém sua prova SHA-256. Extraia o layout novamente.')
    selected=sorted({integer(edit.get('page',1),'Página',1,len(doc))-1 for edit in edits})
    expected={block['id']:block for block in _layout(doc,selected,source_sha256)}
    grouped={};seen=set()
    for edit in edits:
        identifier=edit.get('id')
        if not isinstance(identifier,str) or identifier not in expected or identifier in seen:
            raise ValueError('O bloco traduzido está ausente, repetido ou não pertence à análise da origem.')
        seen.add(identifier);original=expected[identifier]
        page_number=integer(edit.get('page',1),'Página',1,len(doc))-1
        page=doc[page_number]; rect=rectangle(edit,page)
        if page_number+1!=original['page'] or list(rect)!=original['rect']:
            raise ValueError('A página ou a área do bloco mudou. Extraia o layout novamente.')
        text=str(edit.get('text',''))
        if not text.strip(): raise ValueError('O texto traduzido não pode estar vazio.')
        if 'source_text' in edit and edit['source_text']!=original['text']:
            raise ValueError('O bloco original mudou. Extraia o layout novamente.')
        if any(_area(rect & previous[1]) > 0.5 for previous in grouped.get(page_number,[])):
            raise ValueError('Blocos de tradução sobrepostos. Selecione blocos sem sobreposição.')
        grouped.setdefault(page_number,[]).append((edit,rect,text))
    for index,items in grouped.items():
        page=doc[index]
        _reject_pending_redactions(page)
        for edit,rect,text in items: page.add_redact_annot(rect,fill=False)
        page.apply_redactions(images=0,graphics=0,text=0)
        for edit,rect,text in items:
            size=number(edit.get('font_size',11),'Fonte',4,300)
            minimum=number(edit.get('min_font_size',options.get('min_font_size',min(8,size))),'Fonte mínima',4,size)
            # A default 1.5 line height can exceed the entire box of a single
            # footnote. Reserve the renderer's padding, retaining the original
            # font floor. The same shaping and clipping checks still apply.
            spacing=1.5
            if size<10 and '\n' not in text and rect.height<1.55*size:
                spacing=max(1.1,min(1.3,(rect.height-1.05)/size))
            _html_text(page,rect,_checked_text(text),size,color(edit.get('color'),(0,0,0)),minimum=minimum,line_spacing=spacing)


def _detect_forms(doc,pages):
    """Suggest vector boxes/blank lines for human review, never claim OCR inference."""
    fields=[]
    for i in pages:
        page=doc[i]; rectangles=[]
        for drawing in page.get_drawings():
            for item in drawing['items']:
                if item[0]=='re':
                    rect=fitz.Rect(item[1])
                    if 8<=rect.width<=400 and 8<=rect.height<=100: rectangles.append(rect)
                elif item[0]=='l':
                    start,end=item[1:3]
                    if abs(start.y-end.y)<1 and abs(start.x-end.x)>=35:
                        rectangles.append(fitz.Rect(min(start.x,end.x),max(0,start.y-18),max(start.x,end.x),start.y+2))
        seen=[]
        for rect in rectangles:
            if not _page_bounds(page).contains(rect) or any(_area(rect & previous)>_area(rect)*0.8 for previous in seen): continue
            # Occupied cells are labels/content, not blank input fields.
            if page.get_textbox(rect).strip(): continue
            seen.append(rect)
            kind='checkbox' if rect.width<=24 and rect.height<=24 else 'text'
            label=page.get_textbox(fitz.Rect(max(0,rect.x0-180),max(0,rect.y0-20),rect.x1,rect.y0)).strip()
            fields.append(dict(name=f'campo_{i+1}_{len(seen)}',page=i+1,type=kind,rect=list(rect),label=label[-120:],confidence='heuristic'))
    return fields


def _detect_forms_report(doc,pages,options):
    from scan_analysis import analyze, source_mode
    reports=[]; fields=[]
    for index in pages:
        page=doc[index]
        if source_mode(page,options)=='ocr':
            report=analyze(page,index+1,options,_external)
        else:
            detected=_detect_forms(doc,[index])
            for field in detected: field.update(confidence=0.5,source='vector',review_required=True)
            report=dict(page=index+1,source='vector',fields=detected,tables=[dict(rect=list(table.bbox),rows=table.extract(),source='vector',review_required=True) for table in page.find_tables().tables])
        reports.append(report); fields.extend(report['fields'])
    return dict(heuristic=True,review_required=True,fields=fields,pages=reports)


def _pdf_name(value):
    return '/'+''.join(chr(byte) if 33<=byte<=126 and chr(byte) not in '#%()/<>[]{}' else f'#{byte:02X}' for byte in value.encode('utf-8'))


def _radio_value(widget):
    value=widget.on_state()
    if not isinstance(value,str): raise ValueError('O botão de escolha não possui um estado válido.')
    data=re.sub(r'#([0-9a-fA-F]{2})',lambda match:chr(int(match[1],16)),value)
    try: return data.encode('latin1').decode('utf-8')
    except (UnicodeError,ValueError): return data


def _choice_options(widget):
    """Normalize PDF /Opt strings and [export value, display label] pairs."""
    result=[]
    for option in widget.choice_values or []:
        if isinstance(option,str): value,label=option,option
        elif isinstance(option,(list,tuple)) and len(option)==2 and all(isinstance(item,str) for item in option):
            value,label=option
        else: raise ValueError('O campo contém uma opção de seleção inválida: '+widget.field_name)
        result.append((value,label))
    return result


def _form_records(doc,pages):
    records=[]; groups={}
    for index in pages:
        for widget in doc[index].widgets() or []:
            choices=_choice_options(widget) if widget.field_type in (fitz.PDF_WIDGET_TYPE_LISTBOX,fitz.PDF_WIDGET_TYPE_COMBOBOX) else []
            record=dict(page=index+1,name=widget.field_name,value=widget.field_value,type=widget.field_type_string,rect=list(widget.rect),choices=[value for value,label in choices],choice_labels={value:label for value,label in choices},choice_items=[dict(value=value,label=label) for value,label in choices],readonly=bool(widget.field_flags & 1))
            if widget.field_type!=fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
                records.append(record); continue
            key=widget.rb_parent or widget.field_name
            if key not in groups:
                record.update(value='',choices=[],buttons=[]); groups[key]=record; records.append(record)
            group=groups[key]; group['readonly'] |= bool(widget.field_flags & 1); value=_radio_value(widget)
            group['choices'].append(value); group['choice_items'].append(dict(value=value,label=value)); group['buttons'].append(dict(page=index+1,rect=list(widget.rect),value=value))
            if widget.field_value!='Off': group['value']=value
    return records


def _create_radio(doc,field,name):
    choices=field.get('choices',[])
    if not isinstance(choices,list) or len(choices)<2: raise ValueError('Um grupo de escolha precisa de pelo menos duas opções com value e rect.')
    values=[]; widgets=[]
    for choice in choices:
        if not isinstance(choice,dict): raise ValueError('Cada opção precisa de value, rect e, opcionalmente, page.')
        value=choice.get('value')
        if not isinstance(value,str) or not value or value=='Off' or value in values: raise ValueError('As opções devem ter valores únicos, não vazios e diferentes de Off.')
        values.append(value)
        index=integer(choice.get('page',field.get('page',1)),'Página',1,len(doc))-1
        page=doc[index]; widget=fitz.Widget(); widget.field_name=name+'_'+str(len(values)); widget.field_type=fitz.PDF_WIDGET_TYPE_CHECKBOX
        widget.rect=rectangle(choice,page); widget.field_value='Off'; widget.border_width=1; widget.border_color=color(field.get('border_color'),(.5,.5,.5))
        widgets.append(page.add_widget(widget).xref)
        if choice.get('label') is not None:
            label=_checked_text(choice['label']); rect=widget.rect
            label_rect=choice.get('label_rect',[rect.x1+6,rect.y0,_page_bounds(page).x1-12,max(rect.y1,rect.y0+24)])
            _text(page,label,dict(rect=label_rect,font_size=field.get('font_size',12),color=field.get('color')),'text')
    selected=field.get('value','')
    if selected not in ['',*values]: raise ValueError('O valor inicial não pertence às opções do grupo.')
    parent=doc.get_new_xref()
    doc.update_object(parent,'<</FT/Btn/Ff 32768/T '+fitz.get_pdf_str(name)+'/V '+(_pdf_name(selected) if selected else '/Off')+'/Kids['+' '.join(f'{xref} 0 R' for xref in widgets)+']>>')
    for xref,value in zip(widgets,values):
        off=doc.xref_get_key(xref,'AP/N/Off')[1]; on=doc.xref_get_key(xref,'AP/N/Yes')[1]
        doc.xref_set_key(xref,'AP/N',f'<</Off {off} {_pdf_name(value)} {on}>>')
        for key in ('FT','Ff','T','V'): doc.xref_set_key(xref,key,'null')
        doc.xref_set_key(xref,'Parent',f'{parent} 0 R'); doc.xref_set_key(xref,'AS',_pdf_name(value) if value==selected else '/Off')
    # Each group is one terminal field; its widget annotations remain on their pages.
    catalog=doc.pdf_catalog(); roots=doc.xref_get_key(catalog,'AcroForm/Fields')[1]
    references=[int(match[1]) for match in re.finditer(r'(\d+)\s+0\s+R',roots)]
    references=[xref for xref in references if xref not in widgets]+[parent]
    doc.xref_set_key(catalog,'AcroForm/Fields','['+' '.join(f'{xref} 0 R' for xref in references)+']')


def _create_forms(doc,options):
    fields=options.get('fields',[])
    if not isinstance(fields,list) or not fields: raise ValueError('Defina ao menos um campo.')
    names={widget.field_name for page in doc for widget in (page.widgets() or [])}
    types={'text':fitz.PDF_WIDGET_TYPE_TEXT,'checkbox':fitz.PDF_WIDGET_TYPE_CHECKBOX,'choice':fitz.PDF_WIDGET_TYPE_COMBOBOX,'list':fitz.PDF_WIDGET_TYPE_LISTBOX}
    for field in fields:
        if not isinstance(field,dict): raise ValueError('Cada campo deve ser um objeto JSON.')
        name=field.get('name','')
        if not isinstance(name,str) or not name.strip() or name in names: raise ValueError('Os campos precisam de nomes únicos e não vazios.')
        names.add(name); kind=field.get('type','text')
        if kind=='radio': _create_radio(doc,field,name); continue
        if kind not in types: raise ValueError('Tipo de campo inválido.')
        index=integer(field.get('page',1),'Página',1,len(doc))-1
        page=doc[index]; widget=fitz.Widget(); widget.field_name=name; widget.field_type=types[kind]
        widget.rect=rectangle(field,page); widget.text_fontsize=number(field.get('font_size',12),'Fonte',4,100)
        widget.text_color=color(field.get('color'),(0,0,0)); widget.border_color=color(field.get('border_color'),(.5,.5,.5)); widget.border_width=1
        if kind in ('choice','list'):
            choices=field.get('choices',field.get('options',[]))
            if not isinstance(choices,list) or not choices or any(not isinstance(value,str) or not value for value in choices) or len(set(choices))!=len(choices):
                raise ValueError('Defina uma lista de opções únicas e não vazias.')
            if any(not _font_has_text(value,'helv',None) for value in choices): raise ValueError('A aparência de formulário exige caracteres Latin-1; use uma fonte de formulário compatível em outro editor para outros alfabetos.')
            widget.choice_values=choices
        value=field.get('value','')
        if kind=='checkbox': widget.field_value='Yes' if _boolean(value) else 'Off'
        else:
            value=_checked_text(value)
            if kind in ('choice','list') and value and value not in choices: raise ValueError('O valor inicial não pertence às opções do campo.')
            if not _font_has_text(value,'helv',None): raise ValueError('A aparência de formulário exige caracteres Latin-1; nenhuma cópia foi criada.')
            widget.field_value=value
        if _boolean(field.get('multiline',False)) and kind=='text': widget.field_flags=fitz.PDF_TX_FIELD_IS_MULTILINE
        page.add_widget(widget)


def _fill_forms(doc,options):
    # Array entries keep canonically equivalent UTF-8 field names distinct in
    # clients whose native dictionary normalizes String equality (Swift).
    if 'value_entries' in options:
        if 'values' in options: raise ValueError('Use values ou value_entries, não ambos.')
        entries=options['value_entries']
        if not isinstance(entries,list) or not 1<=len(entries)<=100000: raise ValueError('Informe de 1 a 100.000 entradas de formulário.')
        values={}
        for entry in entries:
            if not isinstance(entry,dict) or set(entry)!=set(('name','value')) or not isinstance(entry['name'],str) or not entry['name'] or entry['name'] in values:
                raise ValueError('Cada entrada de formulário exige name único e value, preservados literalmente.')
            values[entry['name']]=entry['value']
    else: values=options.get('values',{})
    if not isinstance(values,dict) or not values or any(not isinstance(name,str) for name in values): raise ValueError('Informe os valores dos campos por nome.')
    existing={widget.field_name for page in doc for widget in (page.widgets() or [])}
    missing=set(values)-existing
    if missing: raise ValueError('Campos inexistentes: '+', '.join(sorted(missing)))
    radio={}
    for page in doc:
        for widget in page.widgets() or []:
            if widget.field_name not in values: continue
            if widget.field_flags & 1: raise ValueError('O campo é somente leitura: '+widget.field_name)
            value=values[widget.field_name]
            if widget.field_type==fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
                radio.setdefault(widget.field_name,[]).append((widget.xref,widget.rb_parent,_radio_value(widget))); continue
            if widget.field_type==fitz.PDF_WIDGET_TYPE_CHECKBOX: widget.field_value=widget.on_state() if _boolean(value) else 'Off'
            elif widget.field_type in (fitz.PDF_WIDGET_TYPE_TEXT,fitz.PDF_WIDGET_TYPE_LISTBOX,fitz.PDF_WIDGET_TYPE_COMBOBOX):
                value=_checked_text(value)
                choices=_choice_options(widget) if widget.field_type!=fitz.PDF_WIDGET_TYPE_TEXT else []
                if choices and value and value not in [item[0] for item in choices]: raise ValueError('Escolha inválida para '+widget.field_name)
                if widget.field_type!=fitz.PDF_WIDGET_TYPE_TEXT and value and not choices: raise ValueError('Escolha inválida para '+widget.field_name)
                label=next((label for export,label in choices if export==value),value) if value else ''
                if not _font_has_text(label,'helv',None): raise ValueError('A aparência de formulário exige caracteres Latin-1; nenhuma cópia foi criada.')
                # MuPDF generates /AP from field_value rather than the /Opt label.
                # Draw the label, then restore the canonical exported value in /V.
                widget.field_value=label
                if value=='':
                    doc.xref_set_key(widget.xref,'V','()')
                    if widget.field_type!=fitz.PDF_WIDGET_TYPE_TEXT: doc.xref_set_key(widget.xref,'I','[]')
            else: raise ValueError('Este tipo de campo não pode ser preenchido como texto: '+widget.field_name)
            widget.update()
            if widget.field_type in (fitz.PDF_WIDGET_TYPE_LISTBOX,fitz.PDF_WIDGET_TYPE_COMBOBOX):
                doc.xref_set_key(widget.xref,'V',fitz.get_pdf_str(value))
                selected=next((index for index,item in enumerate(choices) if item[0]==value),None) if value else None
                doc.xref_set_key(widget.xref,'I',f'[{selected}]' if selected is not None else '[]')
    for name,buttons in radio.items():
        value=values[name]
        if not isinstance(value,str) or value not in ['',*[item[2] for item in buttons]]: raise ValueError('Escolha inválida para '+name)
        for xref,parent,choice in buttons:
            doc.xref_set_key(xref,'AS',_pdf_name(choice) if choice==value else '/Off')
            doc.xref_set_key(parent or xref,'V',_pdf_name(value) if value else '/Off')


def _page_elements(page,options=None):
    """Reading-order blocks and extracted tables, avoiding duplicated table text."""
    from document_layout import page_elements
    return page_elements(page,options)


def _write_base64(stream, data):
    # A multiple of three preserves the encoding across chunks without padding.
    with memoryview(data) as view:
        for offset in range(0,len(view),49152):
            stream.write(base64.b64encode(view[offset:offset+49152]).decode('ascii'))


def _markdown(doc,pages,output,options=None):
    options=options or {}
    from markdown_layout import escape_text, inert_line, page_links, linked_line, list_plan
    with output.open('w',encoding='utf-8') as stream:
        first=True
        def begin_line():
            nonlocal first
            if not first: stream.write('\n')
            first=False
        def emit(text):
            begin_line(); stream.write(text)
        for i in pages:
            page=doc[i]
            if options.get('source') in ('ocr','auto'):
                from scan_analysis import analyze, elements as scan_elements, source_mode
                if source_mode(page,options)=='ocr':
                    analysis=analyze(page,i+1,options,_external)
                    page_items=scan_elements(analysis) if analysis['words'] else _page_elements(page,options)
                else: page_items=_page_elements(page,options)
            elif options.get('source','vector')!='vector': raise ValueError('source deve ser auto, vector ou ocr.')
            else: page_items=_page_elements(page,options)
            sizes=[s['size'] for b in page_items if b['type']==0 for line in b['lines'] for s in line['spans'] if s['text'].strip()]
            body=sorted(sizes)[len(sizes)//2] if sizes else 11
            links=page_links(page,set(pages));lists=list_plan(page_items)
            emit(f'<!-- Página {i+1} -->');emit(f'<a id="pdf-page-{i+1}"></a>');emit('')
            for block_index,block in enumerate(page_items):
                if block['type']==2:
                    rows=block['rows']
                    if not rows: continue
                    width=max(map(len,rows))
                    for n,row in enumerate(rows):
                        emit('| '+' | '.join(escape_text(value).replace('\n','<br>') for value in [*row,*['']*(width-len(row))])+' |')
                        if n==0: emit('| '+' | '.join(['---']*width)+' |')
                    emit('')
                    continue
                if block['type']!=0:
                    # Stream image encoding instead of retaining every page's data URI.
                    begin_line(); stream.write(f'![Imagem da página {i+1}](data:image/{block.get("ext","png")};base64,')
                    _write_base64(stream,block['image']); stream.write(')')
                    continue
                for line_index,line in enumerate(block['lines']):
                    text=''.join(span['text'] for span in line['spans']).strip()
                    if not text: continue
                    listing=lists.get((block_index,line_index))
                    if listing:
                        prefix,skip=listing
                        emit(prefix+linked_line(line,links,skip).strip())
                    else:
                        size=max(span['size'] for span in line['spans'])
                        prefix='# ' if size>=body*1.7 else '## ' if size>=body*1.3 else ''
                        emit(prefix+inert_line(linked_line(line,links).strip()))
                emit('')
            for link in links:
                if not link['used']:
                    emit('['+escape_text(link['label']).replace('\n',' ')+']('+link['target']+')')


def _word(doc,pages,output,options=None):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.image.exceptions import UnrecognizedImageError, InvalidImageStreamError, UnexpectedEndOfFileError
    from docx.shared import Pt, Inches, RGBColor
    from docx.enum.section import WD_SECTION_START
    from document_layout import recurring_marginal_lines, marginal_line_key, word_paragraphs, office_face, office_text_face
    from PIL import Image
    from scan_analysis import analyze, elements, source_mode
    options=options or {}
    result = Document()
    result.core_properties.title=doc.metadata.get('title','')
    result.core_properties.author=doc.metadata.get('author','')
    margins=recurring_marginal_lines(doc,pages)
    def write_paragraph(paragraph,lines):
        paragraph.paragraph_format.space_after=Pt(0)
        paragraph.paragraph_format.space_before=Pt(0)
        for j,line in enumerate(lines):
            if j:
                prior=''.join(span['text'] for span in lines[j-1]['spans'])
                following=''.join(span['text'] for span in line['spans'])
                if prior.endswith(('-','\u00ad')): paragraph.add_run('\n')
                elif not prior[-1:].isspace() and not following[:1].isspace(): paragraph.add_run(' ')
            for span in line['spans']:
                run=paragraph.add_run(span['text']);run.font.size=Pt(span['size'])
                run.font.name=office_text_face(span.get('font','Arial'))
                run.bold=bool(span['flags']&16);run.italic=bool(span['flags']&2);run.font.superscript=bool(span['flags']&1)
                ink=span.get('color',0);run.font.color.rgb=RGBColor((ink>>16)&255,(ink>>8)&255,ink&255)
    for count,i in enumerate(pages):
        page = doc[i]
        section=result.add_section(WD_SECTION_START.NEW_PAGE) if count else result.sections[0]
        bounds=page.rect*page.derotation_matrix
        # Word supports pages up to 22 inches. Preserve source page dimensions
        # in that range; keep its standard page for oversized engineering PDFs.
        if 72<=bounds.width<=1584 and 72<=bounds.height<=1584:
            section.page_width=Pt(bounds.width);section.page_height=Pt(bounds.height)
        section.left_margin=section.right_margin=Pt(min(36,section.page_width.pt*0.1))
        section.top_margin=section.bottom_margin=Pt(min(36,section.page_height.pt*0.1))
        available_width=section.page_width.pt-section.left_margin.pt-section.right_margin.pt
        if source_mode(page,options)=='ocr':
            analysis=analyze(page,i+1,options,_external)
            blocks=elements(analysis) if analysis['words'] else _page_elements(page,options)
        else: blocks=_page_elements(page,options)
        marginal={'header':[],'footer':[]};body_blocks=[]
        for block in blocks:
            key=marginal_line_key(block['lines'][0],bounds) if block['type']==0 and len(block['lines'])==1 else None
            if key in margins: marginal[key[0]].append(block)
            else: body_blocks.append(block)
        # Each selected PDF page has its own section. Do not let a missing or
        # changed header inherit text from the previous source page.
        for zone in ('header','footer'):
            container=getattr(section,zone);container.is_linked_to_previous=False
            entries=sorted(marginal[zone],key=lambda block:(block['bbox'][1],block['bbox'][0]))
            for number,block in enumerate(entries):
                paragraph=container.paragraphs[0] if number==0 else container.add_paragraph()
                write_paragraph(paragraph,block['lines'])
            if entries:
                if zone=='header':
                    distance=max(0,entries[0]['bbox'][1]);section.header_distance=Pt(distance)
                    section.top_margin=Pt(min(section.page_height.pt*0.35,max(section.top_margin.pt,max(block['bbox'][3] for block in entries)+8)))
                else:
                    distance=max(0,bounds.height-max(block['bbox'][3] for block in entries));section.footer_distance=Pt(distance)
                    section.bottom_margin=Pt(min(section.page_height.pt*0.35,max(section.bottom_margin.pt,bounds.height-min(block['bbox'][1] for block in entries)+8)))
        blocks=word_paragraphs(body_blocks)
        sizes=sorted(span['size'] for block in blocks if block['type']==0 for line in block['lines'] for span in line['spans'] if span['text'].strip())
        body=sizes[len(sizes)//2] if sizes else 11
        for block in blocks:
            if block['type']==2:
                rows=block['rows']
                if rows:
                    table=result.add_table(rows=len(rows),cols=max(map(len,rows)))
                    table.style='Table Grid'
                    widths=block.get('column_widths')
                    if widths and len(widths)==len(table.columns) and sum(widths)>0:
                        factor=min(1,available_width/sum(widths));table.autofit=False
                        for column,width in zip(table.columns,widths):
                            column.width=Pt(width*factor)
                            for cell in column.cells: cell.width=Pt(width*factor)
                    covered=set()
                    for merge in block.get('merges',[]):
                        r,c=merge['row'],merge['column'];end_r=r+merge['row_span'];end_c=c+merge['column_span']
                        table.cell(r,c).merge(table.cell(end_r-1,end_c-1))
                        covered.update((rr,cc) for rr in range(r,end_r) for cc in range(c,end_c) if (rr,cc)!=(r,c))
                    heights=block.get('row_heights',[])
                    for r,row in enumerate(rows):
                        if r<len(heights) and 0<heights[r]<section.page_height.pt:
                            table.rows[r].height=Pt(heights[r])
                            table.rows[r].height_rule=WD_ROW_HEIGHT_RULE.AT_LEAST
                        for c,value in enumerate(row):
                            if (r,c) in covered: continue
                            cell=table.cell(r,c);cell.text=str(value or '')
                            style=block.get('cell_styles',{}).get((r,c))
                            if not style: continue
                            if 'background' in style:
                                shade=OxmlElement('w:shd')
                                shade.set(qn('w:fill'),f"{style['background']:06X}")
                                cell._tc.get_or_add_tcPr().append(shade)
                            cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
                            for paragraph in cell.paragraphs:
                                paragraph.paragraph_format.space_before=Pt(0)
                                paragraph.paragraph_format.space_after=Pt(0)
                                paragraph.alignment={'center':WD_ALIGN_PARAGRAPH.CENTER,
                                    'right':WD_ALIGN_PARAGRAPH.RIGHT}.get(style['alignment'],WD_ALIGN_PARAGRAPH.LEFT)
                                for run in paragraph.runs:
                                    run.font.name=office_face(style['font'])
                                    run.font.size=Pt(style['size'])
                                    run.font.bold=bool(style['flags']&16);run.font.italic=bool(style['flags']&2)
                                    run.font.color.rgb=RGBColor.from_string(f"{style['color']:06X}")
                continue
            if block['type']==1:
                try: result.add_picture(io.BytesIO(block['image']),width=Pt(min(available_width,block['bbox'][2]-block['bbox'][0])))
                except (ValueError,TypeError,UnrecognizedImageError,InvalidImageStreamError,UnexpectedEndOfFileError):
                    # Convert a supported PDF image encoding to PNG instead of
                    # silently omitting it from the exported document.
                    with Image.open(io.BytesIO(block['image'])) as image:
                        encoded=io.BytesIO();image.convert('RGBA').save(encoded,format='PNG');encoded.seek(0)
                    result.add_picture(encoded,width=Pt(min(available_width,block['bbox'][2]-block['bbox'][0])))
                continue
            paragraph=result.add_paragraph()
            size=max(span['size'] for line in block['lines'] for span in line['spans'])
            if size>=body*1.7: paragraph.style='Heading 1'
            elif size>=body*1.3: paragraph.style='Heading 2'
            write_paragraph(paragraph,block['lines'])
    result.save(output)


def _powerpoint(doc,pages,output,options):
    from document_layout import powerpoint_table, office_text_face
    from pptx import Presentation
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    result = Presentation(); result.slide_width = Inches(10)
    result.slide_height = Inches(min(20,max(1,10*doc[pages[0]].rect.height/doc[pages[0]].rect.width)))
    mode = options.get('mode','editable')
    if mode not in ('editable','image'): raise ValueError('Modo inválido: editable ou image.')
    for i in pages:
        page = doc[i]; slide = result.slides.add_slide(result.slide_layouts[6])
        scale=min(result.slide_width/page.rect.width,result.slide_height/page.rect.height)
        left=(result.slide_width-page.rect.width*scale)/2; top=(result.slide_height-page.rect.height*scale)/2
        if mode == 'image':
            slide.shapes.add_picture(io.BytesIO(page.get_pixmap(dpi=150).tobytes('png')),int(left),int(top),width=int(page.rect.width*scale),height=int(page.rect.height*scale))
            continue
        # A PowerPoint table has no reliable rotation transform. Keep text
        # frames on rotated pages to retain their original orientation.
        if page.rotation:
            blocks=[dict(type=0,bbox=line['bbox'],lines=[line]) if block['type']==0 else block
                    for block in page.get_text('dict')['blocks']
                    for line in (block['lines'] if block['type']==0 else [None])]
        else:
            blocks=_page_elements(page,options)
        for block in blocks:
            x0,y0,x1,y1 = block['bbox']
            transformed=fitz.Rect(block['bbox'])*page.rotation_matrix
            width=max(1,int((x1-x0)*scale)); height=max(1,int((y1-y0)*scale))
            rotation=page.rotation
            if block['type']==0:
                direction=tuple(block['lines'][0].get('dir',(1,0)))
                turn={(0,-1):270,(0,1):90,(-1,0):180}.get(direction,0)
                if turn in (90,270): width,height=height,width
                rotation=(rotation+turn)%360
            x=int(left+(transformed.x0+transformed.x1)*scale/2-width/2)
            y=int(top+(transformed.y0+transformed.y1)*scale/2-height/2)
            if block['type']==2:
                powerpoint_table(slide,block,x,y,width,height,scale)
            elif block['type']==1:
                picture=slide.shapes.add_picture(io.BytesIO(block['image']),x,y,width=width,height=height)
                picture.rotation=page.rotation
            else:
                box = slide.shapes.add_textbox(x,y,width,height)
                box.rotation=rotation
                frame = box.text_frame; frame.word_wrap=False;frame.auto_size=MSO_AUTO_SIZE.NONE
                frame.margin_left=frame.margin_right=frame.margin_top=frame.margin_bottom=0
                for n,line in enumerate(block['lines']):
                    paragraph = frame.paragraphs[0] if n==0 else frame.add_paragraph()
                    for span in line['spans']:
                        run = paragraph.add_run(); run.text=span['text']; run.font.size=Pt(max(1,min(400,span['size']*scale/12700)))
                        run.font.name=office_text_face(span.get('font','Arial'))
                        run.font.bold=bool(span['flags']&16); run.font.italic=bool(span['flags']&2)
                        ink=span.get('color',0); run.font.color.rgb=RGBColor((ink>>16)&255,(ink>>8)&255,ink&255)
    result.save(output)


def _excel(doc,pages,output,options=None):
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from document_layout import table_groups, spreadsheet_text, format_sheet, office_face
    from scan_analysis import analyze, source_mode
    options=options or {}
    result = Workbook(); result.remove(result.active)
    for i in pages:
        page = doc[i]; sheet = result.create_sheet(f'Página {i+1}'); sheet.freeze_panes='A2'
        if source_mode(page,options)=='ocr':
            analysis=analyze(page,i+1,options,_external)
            from scan_analysis import elements
            groups=elements(analysis)
            if not analysis['words']: raise ValueError('Nenhum texto foi reconhecido na página '+str(i+1)+'. Ajuste idioma/DPI ou forneça uma digitalização mais nítida.')
        else:
            groups=table_groups(page,options)
        prior_table=False;cursor=1
        for group in groups:
            if group['type']==1: continue
            is_table=group['type']==2
            rows=group['rows'] if is_table else [[''.join(span['text'] for span in line['spans'])] for line in group['lines']]
            if not rows: continue
            if (prior_table or is_table) and cursor>1: cursor+=1
            start=cursor
            for row in rows:
                values=[spreadsheet_text(value) for value in row]
                for column,value in enumerate(values,1):
                    cell=sheet.cell(cursor,column,value)
                    cell.data_type='s'  # Preserve literal text without creating formulas or adding visible punctuation.
                cursor+=1
            if is_table:
                for merge in group.get('merges',[]):
                    sheet.merge_cells(start_row=start+merge['row'],start_column=merge['column']+1,
                        end_row=start+merge['row']+merge['row_span']-1,end_column=merge['column']+merge['column_span'])
                for cell in sheet[start]: cell.font=Font(bold=True)
                for (r,c),style in group.get('cell_styles',{}).items():
                    cell=sheet.cell(start+r,c+1)
                    cell.alignment=Alignment(horizontal=style['alignment'])
                    if 'background' in style:
                        cell.fill=PatternFill('solid',fgColor=f"FF{style['background']:06X}")
                    cell.font=Font(name=office_face(style['font']),size=style['size'],
                        bold=r==0 or bool(style['flags']&16),italic=bool(style['flags']&2),
                        color=f"FF{style['color']:06X}")
                sheet.cell(start,1).comment=Comment('Origem: página '+str(i+1)+'; retângulo '+','.join(str(round(value,2)) for value in group['bbox'])+'. Revise a estrutura extraída.','PDF')
            prior_table=is_table
        format_sheet(sheet)
    result.save(output)


def _visual_compare(first,second,output,*,audit_pages=None):
    from PIL import Image, ImageChops, ImageEnhance
    # The transaction layer owns the staging file; streaming is still atomic to callers.
    with output.open('w',encoding='utf-8') as stream:
        stream.write('<!doctype html><html lang="pt-BR"><meta charset="utf-8"><title>Comparação PDF</title><style>body{font-family:system-ui;margin:24px;background:#f4f5fa;color:#202533}.row{display:flex;gap:16px}figure{margin:0;width:33%}img{width:100%;border:1px solid #ccd}section{margin-bottom:32px}figcaption{padding:8px}</style><h1>Comparação visual de PDFs</h1><p>Renderização a 96 DPI. Diferenças pequenas devem ser revisadas no documento original.</p>')
        if audit_pages is not None:
            stream.write('<aside><strong>Conferência da conversão</strong><p>Compare o conteúdo original com a reexportação do Office. '
                         'A sequência usa palavras extraídas e normalizadas. Ela pode mudar mesmo sem perda visual. '
                         'A diferença de cor mede a variação média dos canais RGB na tela. Não representa uma nota de qualidade.</p></aside>')
        for i in range(max(len(first),len(second))):
            images=[]; canvases=[]; diff=None; enhanced=None
            try:
                for document in (first,second):
                    if i<len(document):
                        pix=document[i].get_pixmap(dpi=96,alpha=False)
                        images.append(Image.frombytes('RGB',(pix.width,pix.height),pix.samples))
                        del pix
                    else: images.append(Image.new('RGB',(1,1),'white'))
                size=(max(image.width for image in images),max(image.height for image in images))
                for image in images:
                    if image.size==size: canvases.append(image)
                    else:
                        canvas=Image.new('RGB',size,'white'); canvas.paste(image,(0,0)); canvases.append(canvas)
                diff=ImageChops.difference(*canvases)
                changed=(i>=len(first) or i>=len(second) or first[i].rect!=second[i].rect or diff.getbbox() is not None)
                enhanced=ImageEnhance.Contrast(diff).enhance(3)
                stream.write(f'<section><h2>Página {i+1}: {"alterada" if changed else "igual"}</h2>')
                if audit_pages is not None:
                    from document_layout import conversion_page_summary
                    stream.write(conversion_page_summary(audit_pages[i],diff))
                stream.write('<div class="row">')
                for label,image in zip(('Original','Comparação','Diferenças'),[*canvases,enhanced]):
                    stream.write(f'<figure><img alt="{label}" src="data:image/png;base64,')
                    with io.BytesIO() as data:
                        image.save(data,format='PNG')
                        with data.getbuffer() as buffer: _write_base64(stream,buffer)
                    stream.write(f'"><figcaption>{label}</figcaption></figure>')
                stream.write('</div></section>')
            finally:
                # Release native image allocations before rendering the next page.
                released=set()
                for image in [*images,*canvases,diff,enhanced]:
                    if image is not None and id(image) not in released:
                        released.add(id(image)); image.close()
        stream.write('</html>')


def capabilities():
    from pdf_standards import VERAPDF_VERSION, VERAPDF_SHA256
    office=shutil.which('soffice') or ('/Applications/LibreOffice.app/Contents/MacOS/soffice' if Path('/Applications/LibreOffice.app/Contents/MacOS/soffice').exists() else None)
    java=shutil.which(os.environ.get('PDF_JAVA') or 'java')
    configured=os.environ.get('PDF_VERAPDF_JAR')
    jar=Path(configured).expanduser() if configured else Path(sys.prefix)/'share/verapdf'/f'cli-{VERAPDF_VERSION}.jar'
    jar_status='missing'
    try:
        if jar.is_file():
            with jar.open('rb') as stream: digest=hashlib.file_digest(stream,'sha256').hexdigest()
            jar_status='verified' if digest==VERAPDF_SHA256 else 'integrity-failed'
    except OSError:
        # Paths and exception text can contain private directory names.
        jar_status='unreadable'
    pyhanko=importlib.util.find_spec('pyhanko') is not None
    tesseract=bool(shutil.which('tesseract'))
    return dict(
        version='1.0.0',operations=list(TOOLS),
        dependencies=dict(office=bool(office),ocr=bool(shutil.which('ocrmypdf')),tesseract=tesseract,
                          html=importlib.util.find_spec('playwright') is not None,pyhanko=pyhanko,
                          java=bool(java),verapdf=jar_status=='verified'),
        dependency_status=dict(pyhanko='available' if pyhanko else 'missing',
                               java='executable-found' if java else 'missing',verapdf=jar_status),
        features=dict(atomic_outputs=True,preserves_pdf_encryption=True,editable_powerpoint=True,
                      structured_scan_ocr=tesseract,cryptographic_signatures=pyhanko,
                      independent_standards_validation=bool(java) and jar_status=='verified'),
        limitations=['Layout reconstruction is approximate.','Visual signatures are not cryptographic signatures.',
                     'PDF/A export requires veraPDF approval for the selected profile before publication.',
                     'Dependency checks inspect executable presence and the pinned JAR checksum; Java is not executed.'])


def _cancel_signal(signum, frame):
    raise KeyboardInterrupt


def main():
    signal.signal(signal.SIGTERM,_cancel_signal)
    parser=argparse.ArgumentParser()
    parser.add_argument('operation',nargs='?',choices=[*TOOLS,*ALIASES])
    parser.add_argument('inputs',nargs='*'); parser.add_argument('--output')
    parser.add_argument('--options',default='{}',help='JSON; use PDF_OPTIONS_STDIN=1 para opções sensíveis.')
    parser.add_argument('--capabilities',action='store_true')
    parser.add_argument('--check-workflow-dependencies',action='store_true',help='Verifica etapas JSON em stdin sem executar o fluxo.')
    args=parser.parse_args()
    try:
        if args.check_workflow_dependencies:
            if args.operation or args.inputs or args.output or args.capabilities or args.options != '{}':
                raise ValueError('A verificação de dependências aceita somente etapas por stdin.')
            raw=sys.stdin.buffer.read(1024*1024+1)
            if len(raw)>1024*1024: raise ValueError('A verificação de dependências excede 1 MiB.')
            from workflow_batch import check_dependencies,validate_steps
            steps=validate_steps(json.loads(raw),TOOLS,PDF_OPERATIONS)
            check_dependencies(steps)
            print(json.dumps(dict(ok=True,dependencies_checked=True))); return
        if args.capabilities:
            print(json.dumps(capabilities(),ensure_ascii=False)); return
        if not args.operation or not args.output: parser.error('operation e --output são obrigatórios.')
        options=json.load(sys.stdin) if os.getenv('PDF_OPTIONS_STDIN')=='1' else json.loads(args.options)
        signature_steps=options.get('steps',[]) if isinstance(options,dict) and isinstance(options.get('steps',[]),list) else []
        private_operations={'digital-sign','signature-request-send','signature-request-status','signature-request-download'}
        private_signing=args.operation in private_operations or any(isinstance(step,dict) and step.get('operation') in private_operations for step in signature_steps)
        if private_signing and os.getenv('PDF_OPTIONS_STDIN')!='1': raise ValueError('Assinaturas exigem opções por stdin (PDF_OPTIONS_STDIN=1), para manter PINs e credenciais fora dos argumentos do processo.')
        run(args.operation,args.inputs,args.output,options)
        print(json.dumps(dict(ok=True,output=args.output),ensure_ascii=False))
    except KeyboardInterrupt:
        print(json.dumps(dict(ok=False,error='Operação cancelada.',code='Cancelled'),ensure_ascii=False),file=sys.stderr)
        sys.exit(130)
    except Exception as exc:
        print(json.dumps(dict(ok=False,error=str(exc),code=type(exc).__name__),ensure_ascii=False),file=sys.stderr)
        sys.exit(1)
if __name__=='__main__': main()
