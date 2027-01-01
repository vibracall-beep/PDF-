from pathlib import Path
from tempfile import TemporaryDirectory
import io,tarfile,stat,zipfile
import json,hashlib,unittest
import mac_installer as m

def make_package(root,script,extra=None,wrong=False):
    buff=io.BytesIO()
    files={'Contents/Info.plist':b'info','Contents/Resources/release.txt':b'a'*64,
        'Contents/MacOS/PDFInstaller':b'native','Contents/Resources/PDF.icns':b'icon',
        'Contents/_CodeSignature/CodeResources':b'seal','Contents/Resources/install-binary.sh':script.read_bytes()}
    if extra: files.update(extra)
    with zipfile.ZipFile(buff,'w') as z:
        for key,data in files.items():
            info=zipfile.ZipInfo(key)
            info.create_system=3;info.external_attr=(stat.S_IFREG | (0o755 if key.endswith('PDFInstaller') else 0o644))<<16
            z.writestr(info,data)
    body=buff.getvalue()
    archive=root/'test.tar.gz'
    manifest={'files':{'InstallerPayload.zip':{'type':'file','size':len(body),'sha256':'c'*64 if wrong else hashlib.sha256(body).hexdigest()},
        'PDF.app/Contents/MacOS/PDF':{'sha256':'a'*64}}}
    with tarfile.open(archive,'w:gz') as tar:
        item=tarfile.TarInfo('PDF-distribution');item.type=tarfile.DIRTYPE;tar.addfile(item)
        for path,data in [('PDF-distribution/manifest.json',json.dumps(manifest).encode()),(m.PAYLOAD,body)]:
            member=tarfile.TarInfo(path);member.size=len(data);tar.addfile(member,io.BytesIO(data))
    return archive

class ManagerZIP(unittest.TestCase):
    def setUp(self):
        root=TemporaryDirectory();self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.script=self.root/'install-binary.sh'
        self.script.write_bytes(b'#!/bin/bash\n# PDF_MANAGER_V1\nexit 0\n')

    def payload(self,extra=None,wrong=False):
        return make_package(self.root,self.script,extra,wrong)

    def test_native_gui_reproducibility_and_legacy_launcher(self):
        source=self.payload();sha=m.file_digest(source)
        first=m.build(source,self.script,sha,self.root/'a.zip')
        self.assertEqual(first,m.build(source,self.script,sha,self.root/'b.zip'))
        with zipfile.ZipFile(self.root/'a.zip') as z:
            self.assertEqual(z.read('PDF-Mac/PDF-arm64.tar.gz.sha256'),(sha+'  PDF-arm64.tar.gz\n').encode())
            self.assertEqual(z.getinfo('PDF-Mac/Instalar PDF.app/Contents/MacOS/PDFInstaller').external_attr>>16,0o100755)
            self.assertIn('Apple M4',z.read('PDF-Mac/LEIA-ME.txt').decode())
            self.assertIn('PDF-Mac/Instalar-PDF.command',z.namelist())

    def test_never_publish_changed_helper_or_signed_inputs(self):
        for files,wrong in [({'Contents/Resources/install-binary.sh':b'unreviewed'},False),
                            ({'Contents/Resources/release.txt':b'0'*64},False),
                            ({'../../foreign':b'unknown'},False), (None,True)]:
            source=self.payload(files,wrong);trial=self.root/'out.zip'
            with self.assertRaises(ValueError): m.build(source,self.script,m.file_digest(source),trial)
            self.assertFalse(trial.exists())
