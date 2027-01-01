"""Hardware policy, early refusal, GUI packaging and installation state."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import binary_update as updater

SCRIPTS=Path(__file__).resolve().parent
INSTALLER=SCRIPTS/'install-binary.sh'
GATES=INSTALLER.read_text().split('# PDF_CHIP_FUNCTIONS_BEGIN')[1].split('# PDF_CHIP_FUNCTIONS_END')[0]


class HardwareTests(unittest.TestCase):
    def test_shell_and_updater_agree_across_models(self):
        samples=[(f'Apple M{i}{suffix}', i>=4) for i in (0,1,2,3,4,5,6,7,9,10,15,100)
                 for suffix in ('',' Pro',' Max',' Ultra')]
        samples+= [(x, False) for x in ('', 'Intel Core i9','Apple','Apple M01','Apple M5copy',
                    'Mac M3 Pro','Apple M4 Max Ultra','M4','Apple M4\n','Apple M1 (Virtual)')]
        probe=GATES+'\nfor v in "$@";do if pdf_chip_supported "$v";then echo 1; else echo 0;fi;done\n'
        lines=subprocess.check_output(['/bin/bash','-c',probe,'fixture',*(s for s,_ in samples)],text=True).splitlines()
        self.assertEqual(len(lines),len(samples))
        for (chip,expected),actual in zip(samples,lines):
            with self.subTest(chip=chip):
                self.assertEqual(actual,str(int(expected)))
                self.assertEqual(updater.compatible_chip(chip),expected)

    def test_rejection_precedes_temporary_files_and_recovery(self):
        with tempfile.TemporaryDirectory() as raw:
            dest=Path(raw)
            old=dest/'PDF.app'; old.mkdir()
            data=old/'example';data.write_bytes(b'original')
            for arch,system,chip in [('arm64','26.7','Apple M3 Max'),('x86_64','27.3','Apple M4'),
                                     ('arm64','25.1','Apple M5 Pro'),('arm64','26.3','')]:
                with patch.object(sys,'platform','darwin'),patch.object(subprocess,'check_output',side_effect=[arch,system,chip]),patch.object(updater,'verify_manifest') as verify:
                    with self.assertRaises(ValueError):updater.install(dest,dest)
                    verify.assert_not_called()
            self.assertEqual(data.read_bytes(),b'original')
            self.assertEqual(list(dest.iterdir()),[old])

    def test_test_stage_is_never_a_user_install(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'_temp';root.mkdir()
            host='Apple M1 (Virtual)'
            with patch.dict(os.environ,{'RUNNER_TEMP':str(root),'GITHUB_ACTIONS':'true'}):
                for leaf,expected in [('Applications',False),('pdf-installed',True),('pdf-cross-installed',True),
                        ('pdf-binary-installed',True),('PDF instalação job/Aplicativos isolados',True),('other/Aplicativos isolados',False)]:
                    test=root/leaf;test.mkdir(parents=True)
                    for chip,ok in ((host,expected),('Apple M1',False),('Apple M3 Pro',False)):
                        with self.subTest(chip=chip, leaf=leaf):
                            self.assertEqual(updater.fixture_host(chip,test),ok)
                            code=subprocess.run(['/bin/bash','-c',GATES+'\npdf_test_destination "$1" "$2"','test',chip,str(test)]).returncode
                            self.assertEqual(code,0 if ok else 1)
                with patch.dict(os.environ,{'GITHUB_ACTIONS':'false'}):
                    self.assertFalse(updater.fixture_host(host,root/'pdf-binary-installed'))

    def test_real_host_when_available(self):
        if sys.platform=='darwin':
            brand=subprocess.check_output(['/usr/sbin/sysctl','-n','machdep.cpu.brand_string'],text=True).strip()
            expected=0 if updater.compatible_chip(brand) else 78
            with tempfile.TemporaryDirectory() as root:
                dest=Path(root)/'Never create'
                result=subprocess.run(['/bin/bash',INSTALLER,'--check-host',dest])
                self.assertEqual(result.returncode,expected)
                self.assertFalse(dest.exists())
        else:
            result=subprocess.run(['/bin/bash',INSTALLER,'--check-host'],capture_output=True)
            self.assertNotEqual(result.returncode,0)

    def test_graphical_manager_compile_on_macos(self):
        if sys.platform!='darwin':
            self.assertIn('MacEligibility.supported',(SCRIPTS/'MacInstaller.swift').read_text())
            return
        with tempfile.TemporaryDirectory() as work:
            exe=Path(work)/'Manager'
            subprocess.run(['xcrun','swiftc','-swift-version','5','-target','arm64-apple-macosx26.0',
                            '-parse-as-library',SCRIPTS/'MacInstaller.swift',SCRIPTS.parent/'Sources/PDF/MacEligibility.swift','-o',exe],
                            check=True,timeout=180)
            subprocess.run([exe,'--audit-window'],check=True,timeout=60)
