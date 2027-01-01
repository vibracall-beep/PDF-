"""Round trips, tampering and exact argument preservation for a synthetic Mac package."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
import zipfile

import mac_installer as installer


class InstallerTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix='PDF espaços & $ ')
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.package=self.root/'package'
        self.package.write_bytes(os.urandom(135000))
        self.sha=installer.file_digest(self.package)
        self.script=self.root/'script'
        self.script.write_bytes(b'#!/bin/bash\nprintf "%s\\n" "$@"\n')
        self.zip=self.root/installer.NAME

    def build(self,target=None):
        return installer.build(self.package,self.script,self.sha,target or self.zip)

    def test_reproducibility_and_position_independence(self):
        proof=self.build()
        other=self.root/'again.zip'
        self.assertEqual(proof,self.build(other))
        self.assertEqual(self.zip.read_bytes(),other.read_bytes())
        self.assertEqual(proof['sha256'],hashlib.sha256(self.zip.read_bytes()).hexdigest())
        self.assertEqual(proof['archiveSHA256'],self.sha)
        with zipfile.ZipFile(self.zip) as zipped:
            named=zipped.getinfo('PDF-Mac/Instalar-PDF.command')
            self.assertEqual(named.external_attr>>16,stat.S_IFREG|0o755)
            self.assertEqual(zipped.read('PDF-Mac/PDF-arm64.tar.gz'),self.package.read_bytes())
            self.assertTrue(zipped.read(named).endswith(self.script.read_bytes()))
            self.assertIn(self.sha,zipped.read('PDF-Mac/LEIA-ME.txt').decode())
            zipped.extractall(self.root)
        folder=self.root/'PDF-Mac';launcher=folder/installer.COMMAND
        for values in ([],[str(self.root/'Aplicativos pessoais')]):
            result=subprocess.run(['/bin/bash',str(launcher),*values],cwd='/',capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout.splitlines()[1:],[str(folder/installer.ARCHIVE),self.sha,*values])
        result=subprocess.run(['/bin/bash',launcher,'one','two'],cwd='/',capture_output=True)
        self.assertNotEqual(result.returncode,0)

    def test_command_refuses_missing_tar_and_symlinks(self):
        launcher=self.root/installer.COMMAND
        launcher.write_bytes(installer.command(self.sha,self.script.read_bytes()))
        for link in [False,True]:
            if link: (self.root/installer.ARCHIVE).symlink_to(self.package)
            result=subprocess.run(['/bin/bash',launcher],capture_output=True)
            self.assertNotEqual(result.returncode,0);self.assertNotIn(self.sha.encode(),result.stdout)
        self.assertTrue(self.package.is_file())

    def test_wrong_inputs_and_preexisting_destinations(self):
        self.zip.write_bytes(b'earlier')
        with self.assertRaises(FileExistsError): self.build()
        self.assertEqual(self.zip.read_bytes(),b'earlier')
        self.zip.unlink()
        for invalid in ['0'*64,'$HOME','a'*64+'\n','echo test','']:
            with self.assertRaises(ValueError):installer.build(self.package,self.script,invalid,self.zip)
        self.assertFalse(self.zip.exists())
        self.script.write_bytes(b'bad')
        with self.assertRaises(ValueError):self.build()
        self.assertFalse(self.zip.exists())
        self.script.unlink();self.script.symlink_to(self.package)
        with self.assertRaises(ValueError):self.build()

    def test_content_or_mode_changes_and_extra_members_are_rejected(self):
        self.build()
        for change in ['guide','tar','command','permissions','extra']:
            output=self.root/(change+'.zip')
            with zipfile.ZipFile(self.zip) as z,zipfile.ZipFile(output,'w') as altered:
                for info in z.infolist():
                    data=z.read(info)
                    if change=='permissions':info.external_attr=(stat.S_IFREG|0o777)<<16
                    if (change=='guide' and info.filename.endswith('.txt') or
                        change=='tar' and info.filename.endswith('.gz') or
                        change=='command' and info.filename.endswith('.command')):
                        data+=b'x'
                    altered.writestr(info,data)
                if change=='extra':altered.writestr('unapproved.txt',b'test')
            with self.assertRaises(ValueError):installer.verify(output,self.sha,self.script.read_bytes())

    def test_full_original_shell_parses_with_the_standalone_launcher(self):
        from test_manager_graphic import make_package
        self.script=Path(__file__).resolve().parents[1]/'scripts/install-binary.sh'
        # Arbitrary bytes no longer contain the required signed manager.
        with self.assertRaises((ValueError, installer.tarfile.ReadError)):
            self.build()
        self.assertFalse(self.zip.exists())
        self.package=make_package(self.root,self.script)
        self.sha=installer.file_digest(self.package)
        self.build()
        with zipfile.ZipFile(self.zip) as z: data=z.read('PDF-Mac/Instalar-PDF.command')
        self.assertTrue(data.endswith(self.script.read_bytes()))
        subprocess.run(['/bin/bash','-n'],input=data,check=True)
        self.assertNotIn(b'xattr -d',data)
        self.assertNotIn(b'spctl --master-disable',data)
