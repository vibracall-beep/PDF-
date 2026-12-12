"""Use a fresh Homebrew cask catalog for the isolated macOS build only."""
import json
import os
import re
import subprocess
import tempfile

# The vendor replaced the 26.8.3 disk images on 2026-11-28 without a
# version bump. Older runner images retain the superseded cask checksum.
# https://github.com/Homebrew/homebrew-cask/commit/45b6a3d460fabfdb34cc9e51853641df3a2b6868
# https://download.documentfoundation.org/libreoffice/stable/26.8.3/mac/aarch64/LibreOffice_26.8.3_MacOS_aarch64.dmg.sha256
ARM64_SHA256 = '66524a2350123ab7dfd48c76be86f3e8e371fb2e2acb606cd0e734e9aa455454'


def install():
    # Keep the runner's existing formula cache intact. With no cached cask
    # index, brew must fetch and authenticate current metadata itself.
    with tempfile.TemporaryDirectory(prefix='pdf-cask-', dir=os.environ['RUNNER_TEMP']) as cache:
        env = dict(os.environ, HOMEBREW_CACHE=cache)
        raw = subprocess.check_output(['brew', 'info', '--json=v2', '--cask', 'libreoffice'], env=env)
        cask, = json.loads(raw)['casks']
        version, checksum = cask['version'], cask['sha256']
        if (cask['token'] != 'libreoffice' or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', version)
                or not re.fullmatch(r'[0-9a-f]{64}', checksum)):
            raise ValueError('Metadados inválidos do LibreOffice.')
        if version == '26.8.3' and checksum != ARM64_SHA256:
            raise ValueError('O catálogo do LibreOffice 26.8.3 não contém o SHA-256 arm64 vigente.')
        print(f'LibreOffice {version}, SHA-256 esperado pelo Homebrew: {checksum}', flush=True)
        subprocess.run(['brew', 'install', '--cask', 'libreoffice'], env=env, check=True)


if __name__ == '__main__':
    install()
