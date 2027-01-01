"""One-download macOS wrapper for the exact upstream installer and archive.

The outer file is reproducible and uncompressed. The owner receipt binds the
ZIP to a real clean installation of the same file on the cross-platform Mac.
"""
import argparse
import hashlib
import io
import tarfile
import json
import os
import platform
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile

ARCHIVE='PDF-arm64.tar.gz'
NAME='Instalar-PDF-Mac.zip'
FOLDER='PDF-Mac'
COMMAND='Instalar-PDF.command'
GUIDE='LEIA-ME.txt'
MAXIMUM=2*1024**3
LIMIT=MAXIMUM-2*1024**2
INTRO="""PDF para Mac

1. Extraia a pasta PDF-Mac inteira. Mantenha os três arquivos juntos.
2. Abra Instalar-PDF.command. A instalação usa a sua pasta Aplicativos.
3. Quando terminar, abra PDF em Aplicativos dentro da sua pasta pessoal.

Feche o PDF antes de atualizar. Nenhum documento precisa ser selecionado.
Se preferir usar o Terminal, digite /bin/bash seguido de um espaço, arraste
Instalar-PDF.command para a janela e pressione Return.

Requer macOS 26 ou posterior e um Mac Apple Silicon. Não exige assinatura
de desenvolvedor, Xcode, Homebrew ou Python instalado pelo usuário.

O aplicativo tem assinatura local ad hoc, sem notarização. Confira a origem
e o SHA-256 do ZIP antes de abri-lo. Para um aviso de desenvolvedor não
identificado, siga as opções do macOS em Ajustes do Sistema > Privacidade e
Segurança somente se tiver verificado o pacote. Se houver alerta de malware,
dano ou falha de integridade, interrompa a instalação. Mantenha as proteções
do macOS ativas.
"""


def require(valid,message):
    if not valid: raise ValueError(message)


def file_digest(path):
    with path.open('rb') as source:
        return stream_digest(source)


def stream_digest(source):
    digest=hashlib.sha256()
    for chunk in iter(lambda:source.read(1024*1024),b''):
        digest.update(chunk)
    return digest.hexdigest()


def command(sha,script):
    require(isinstance(sha,str) and re.fullmatch('[a-f0-9]{64}',sha),'Invalid archive digest.')
    require(0<len(script)<=1024*1024 and script.startswith(b'#!/bin/bash\n') and b'\0' not in script,
            'Expected the original Bash installer.')
    return ('''#!/bin/bash
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
if [[ $# -gt 1 ]]; then printf '%s\\n' 'Indique no máximo uma pasta de destino.' >&2; exit 1; fi
PDF_MAC_FOLDER="$(cd -P -- "$(/usr/bin/dirname "$0")" && pwd -P)"
PDF_MAC_TAR="$PDF_MAC_FOLDER/PDF-arm64.tar.gz"
if [[ ! -f "$PDF_MAC_TAR" || -L "$PDF_MAC_TAR" ]]; then
  printf '%s\\n' 'Extraia a pasta PDF-Mac inteira. Mantenha o pacote de instalação ao lado deste comando.' >&2
  exit 1
fi
printf '%s\\n' 'Instalando o PDF neste Mac. O pacote será verificado antes da instalação.'
set -- "$PDF_MAC_TAR" "''' + sha + '''" "$@"
''').encode()+script


MANAGER = 'Instalar PDF.app'
PAYLOAD = 'PDF-distribution/InstallerPayload.zip'
NEW_INTRO = """PDF para Apple M4 ou superior • macOS 26 ou posterior

1. Confira a origem e a integridade do ZIP. Extraia a pasta PDF-Mac inteira.
2. Mantenha juntos o aplicativo de instalação, o pacote, o arquivo de
   verificação e os demais itens. Feche o PDF. Reserve 15 GB livres.
3. Abra Instalar PDF.app e escolha Instalar PDF ou Atualizar PDF.
   Se solicitado, selecione a pasta PDF-Mac extraída.
4. Aguarde a verificação completa. O PDF ficará em Aplicativos dentro
   da sua pasta pessoal. A opção Desinstalar move apenas o aplicativo
   atual para o Lixo e mantém suas cópias e seus documentos.
5. O comando Instalar-PDF.command fica disponível como alternativa.

Assinatura local sem notarização. Não é necessário instalar ferramentas de
desenvolvedor, assinar um programa pago ou desativar proteções. Se o macOS
solicitar confirmação, consulte https://support.apple.com/pt-br/102445 e
confira a origem e a integridade. Interrompa diante de alerta de malware,
arquivo danificado ou divergência no código.
"""


def graphical(script):
    return b'\n# PDF_MANAGER_V1\n' in script


def manager_files(stream,script):
    # The authenticated manifest is the first member, followed by the
    # manager. Never unpack names, modes or arbitrary content from a TAR.
    required = {'Contents/Info.plist','Contents/Resources/install-binary.sh',
                'Contents/Resources/PDF.icns','Contents/MacOS/PDFInstaller',
                'Contents/Resources/release.txt','Contents/_CodeSignature/CodeResources'}
    stream.seek(0)
    with tarfile.open(fileobj=stream,mode='r|gz') as tar:
        folder=tar.next(); manifest=tar.next()
        require(folder and folder.isdir() and folder.name=='PDF-distribution' and
                manifest and manifest.isfile() and manifest.name=='PDF-distribution/manifest.json'
                and 0 < manifest.size <= 32*1024**2, 'Unexpected distribution prefix.')
        records=json.loads(tar.extractfile(manifest).read())
        item=tar.next()
        require(item and item.name==PAYLOAD and item.isfile() and not item.sparse
                and 0 < item.size <= 16*1024**2, 'Missing native installer.')
        payload=tar.extractfile(item).read()
        fields=records['files']['InstallerPayload.zip']
        require(fields['type']=='file' and fields['size']==len(payload) and
                fields['sha256']==hashlib.sha256(payload).hexdigest(), 'Manager payload differs from manifest.')
    stream.seek(0)
    result={}
    with zipfile.ZipFile(io.BytesIO(payload)) as manager:
        require(sorted(manager.namelist())==sorted(required),'Manager file inventory mismatch.')
        for key in sorted(required):
            info=manager.getinfo(key)
            mode=0o755 if key.endswith('/PDFInstaller') else 0o644
            require(info.file_size>0 and info.file_size<=16*1024**2 and info.compress_type==zipfile.ZIP_STORED
                    and info.external_attr>>16==stat.S_IFREG|mode and info.create_system==3
                    and info.orig_filename==key, 'Invalid manager member.')
            content=manager.read(info)
            if key.endswith('/install-binary.sh'):
                require(content==script,'Installer script differs from signed manager.')
            if key.endswith('/release.txt'):
                target=records['files']['PDF.app/Contents/MacOS/PDF']['sha256']
                require(re.fullmatch('[a-f0-9]{64}',target) and content==target.encode('ascii'),
                        'Manager is for a different executable.')
            result[FOLDER+'/'+MANAGER+'/'+key]=(mode,content)
    return result


def entries(sha,script,manager=None):
    result = {FOLDER+'/'+COMMAND:(0o755,command(sha,script)),
            FOLDER+'/'+GUIDE:(0o644,((NEW_INTRO if graphical(script) else INTRO)+'\nSHA-256 do arquivo interno '+ARCHIVE+'\n'+sha+'\n').encode()),
            FOLDER+'/'+ARCHIVE:(0o644,None)}
    if graphical(script):
        require(manager,'Native installer required.')
        result.update(manager)
        result[FOLDER+'/'+ARCHIVE+'.sha256']=(0o644,(sha+'  '+ARCHIVE+'\n').encode('ascii'))
    return result


def verify(zip_path,sha,script):
    require(zip_path.stat().st_size<MAXIMUM,'Installer ZIP too large.')
    with zipfile.ZipFile(zip_path) as z:
        manager=None
        if graphical(script):
            with z.open(FOLDER+'/'+ARCHIVE) as raw:
                require(stream_digest(raw)==sha,'Graphical package archive changed.')
                manager=manager_files(raw,script)
        expected=entries(sha,script,manager)
        require(z.namelist()==list(expected),'Unexpected installer ZIP contents.')
        for name,(mode,content) in expected.items():
            item=z.getinfo(name)
            require(item.create_system==3 and item.external_attr>>16==stat.S_IFREG|mode
                    and item.compress_type==zipfile.ZIP_STORED and not item.flag_bits&1,
                    'Unexpected file permissions or encoding.')
            if content is not None:
                require(item.file_size==len(content) and z.read(item)==content,'Changed launcher or guide.')
            else:
                with z.open(item) as stream:
                    require(stream_digest(stream)==sha,'Installer archive does not match its source.')
    return dict(name=NAME,bytes=zip_path.stat().st_size,sha256=file_digest(zip_path),archiveSHA256=sha,
                launcherSHA256=hashlib.sha256(command(sha,script)).hexdigest())


def build(archive,installer,sha,destination):
    for path in (archive,installer):
        require(stat.S_ISREG(path.lstat().st_mode),'Input must be an ordinary file.')
    require(0<archive.stat().st_size<LIMIT and installer.stat().st_size<=1024*1024,'Invalid package sizes.')
    script=installer.read_bytes()
    require(file_digest(archive)==sha,'Archive digest mismatch.')
    with archive.open('rb') as raw:
        expected=entries(sha,script,manager_files(raw,script) if graphical(script) else None)
    with destination.open('xb') as output:
        try:
            with zipfile.ZipFile(output,mode='w') as z:
                for name,(mode,content) in expected.items():
                    info=zipfile.ZipInfo(name,(2026,1,1,0,0,0))
                    info.create_system=3
                    info.external_attr=(stat.S_IFREG|mode)<<16
                    if content is not None: z.writestr(info,content)
                    else:
                        info.file_size=archive.stat().st_size
                        with archive.open('rb') as source,z.open(info,'w') as target:
                            shutil.copyfileobj(source,target,1024*1024)
            output.flush();os.fsync(output.fileno())
            return verify(destination,sha,script)
        except BaseException:
            try:
                if os.path.samestat(os.fstat(output.fileno()),destination.lstat()): destination.unlink()
            except FileNotFoundError: pass
            raise


def exercise(directory,source,sha,runner):
    require(platform.system()=='Darwin' and platform.machine()=='arm64','Requires Apple Silicon.')
    archive=directory/ARCHIVE
    installer=directory/'install-binary.sh'
    require(installer.read_bytes()==source.read_bytes(),'Source and published installers differ.')
    if archive.stat().st_size>=LIMIT:
        require(file_digest(archive)==sha,'Refusing an unverified multipart source.')
        return dict(mode='separate-files',archiveSHA256=sha)
    with tempfile.TemporaryDirectory(prefix='PDF instalação ',dir=runner) as temp:
        base=Path(temp);pack=base/NAME
        proof=build(archive,installer,sha,pack)
        subprocess.run(['/usr/bin/ditto','-x','-k',str(pack),str(base/'Extração')],check=True,timeout=240)
        folder=base/'Extração'/FOLDER
        launcher=folder/COMMAND
        require(os.access(launcher,os.X_OK) and not launcher.is_symlink()
                and launcher.read_bytes()==command(sha,source.read_bytes()),'Extracted launcher differs.')
        require(file_digest(folder/ARCHIVE)==sha,'Extracted archive differs.')
        destination=base/'Aplicativos isolados'
        if graphical(installer.read_bytes()):
            # Keep the accented source. Use a fixed empty CI-only destination
            # so OS path normalization cannot change the hardware decision.
            destination=runner/'pdf-binary-installed'
            require(not os.path.lexists(destination),'Installation fixture must start empty.')
            manager=folder/MANAGER
            executable=manager/'Contents/MacOS/PDFInstaller'
            subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(manager)],check=True,timeout=180)
            subprocess.run([str(executable),'--audit-window'],check=True,timeout=60)
            # Negative test must stop before publishing or modifying any app.
            chip=subprocess.check_output(['/usr/sbin/sysctl','-n','machdep.cpu.brand_string'],text=True).strip()
            if chip=='Apple M1 (Virtual)':
                refused=base/'Mac incompatível'
                check=subprocess.run([str(launcher),str(refused)],timeout=15,cwd=runner)
                require(check.returncode==78 and not refused.exists(),'Unsupported installation was not refused.')
            subprocess.run([str(executable),'--audit-staging',str(destination)],check=True,timeout=1500,cwd=runner)
        else:
            subprocess.run([str(launcher),str(destination)],check=True,timeout=1500,cwd=runner)
        app=destination/'PDF.app'
        require((app/'Contents/MacOS/PDF').is_file(),'No app was installed.')
        subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(app)],check=True,timeout=180)
        if graphical(installer.read_bytes()):
            check=subprocess.run([str(app/'Contents/MacOS/PDF'),'--machine-check'],timeout=18)
            require(check.returncode==(78 if chip=='Apple M1 (Virtual)' else 0),'The app launched on the wrong chip.')
            print('Graphic installer checked. Staging processor:',chip,'Launch decision:',check.returncode)
        return dict(proof,mode='single',freshInstall=True,sealVerified=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('directory','source','runner','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--sha',required=True)
    args=parser.parse_args()
    info=exercise(args.directory,args.source,args.sha,args.runner)
    with args.output.open('x') as fp: json.dump(info,fp,sort_keys=True)
    print('macOS installer check',json.dumps(info,sort_keys=True))
