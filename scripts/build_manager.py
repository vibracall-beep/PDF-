"""Build and verify the signed, native installer before archiving PDF."""
import argparse
import hashlib
from pathlib import Path
import os
import plistlib
import shutil
import stat
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent

def build_manager(destination, app):
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    target = app / "Contents/MacOS/PDF"
    with tempfile.TemporaryDirectory(prefix="PDF-manager-") as work:
        bundle = Path(work) / "Instalar PDF.app"
        resources = bundle / "Contents/Resources"
        binary = bundle / "Contents/MacOS/PDFInstaller"
        resources.mkdir(parents=True)
        binary.parent.mkdir()
        metadata = {k: info[k] for k in ("CFBundleShortVersionString", "CFBundleVersion", "LSMinimumSystemVersion")}
        metadata.update(CFBundleName="Instalar PDF", CFBundleDisplayName="Instalar PDF",
                        CFBundleIdentifier="local.pdf.manager", CFBundleExecutable="PDFInstaller",
                        CFBundleIconFile="PDF", CFBundlePackageType="APPL", NSHighResolutionCapable=True,
                        CFBundleDevelopmentRegion="pt_BR")
        (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps(metadata))
        shutil.copyfile(app / "Contents/Resources/PDF.icns", resources / "PDF.icns")
        shutil.copyfile(ROOT / "install-binary.sh", resources / "install-binary.sh")
        # Pin the signed app executable in the sealed helper. Its code directory
        # binds the resource seal and Info.plist; verify these before the runtime.
        (resources/"release.txt").write_text(hashlib.sha256(target.read_bytes()).hexdigest())
        subprocess.run(["xcrun","swiftc","-swift-version","5","-target","arm64-apple-macosx26.0",
                        "-parse-as-library","-O",str(ROOT/"MacInstaller.swift"),
                        str(ROOT.parent/"Sources/PDF/MacEligibility.swift"),"-o",str(binary)],check=True,timeout=180)
        subprocess.run(["/usr/bin/codesign","--force","--sign","-","--timestamp=none",str(bundle)],check=True)
        subprocess.run(["/usr/bin/codesign","--verify","--deep","--strict",str(bundle)],check=True)
        subprocess.run([str(binary),"--audit-window"],check=True,timeout=45)
        with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_STORED) as output:
            for file in sorted(bundle.rglob("*")):
                if file.is_dir(): continue
                if file.is_symlink() or not file.is_file():
                    raise ValueError("Installer contains an unexpected entry.")
                item=zipfile.ZipInfo(file.relative_to(bundle).as_posix(),(2026,1,1,0,0,0))
                item.create_system=3
                item.external_attr=(stat.S_IFREG | (0o755 if file==binary else 0o644)) << 16
                output.writestr(item,file.read_bytes())

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("app",type=Path)
    parser.add_argument("destination",type=Path)
    args=parser.parse_args()
    build_manager(args.destination,args.app)
