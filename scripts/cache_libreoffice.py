"""Prime a fresh CI runner's Homebrew cache from verified LibreOffice mirrors."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

# The Document Foundation .dmg.sha256 and Homebrew's arm64 cask agree.
# https://download.documentfoundation.org/libreoffice/stable/26.8.3/mac/aarch64/
DMG = 'LibreOffice_26.8.3_MacOS_aarch64.dmg'
SHA256 = '66524a2350123ab7dfd48c76be86f3e8e371fb2e2acb606cd0e734e9aa455454'
SIZE = 300731117
# All three URLs are for the identical release. Never trust a mirror's own hash.
URLS = tuple(base + '/libreoffice/stable/26.8.3/mac/aarch64/' + DMG for base in (
    'https://miroir.univ-lorraine.fr/documentfoundation',
    'https://mirror.init7.net/tdf',
    'https://download.documentfoundation.org',
))


def verified(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != SIZE:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == SHA256


def prepare(cache, destination):
    # Ask brew for its own current location. Never substitute a different version.
    if not re.fullmatch(r'(?:[0-9a-f]{64}--)?' + re.escape(DMG), destination.name):
        print('Outra versão do LibreOffice. O Homebrew fará a transferência e a verificação.')
        return
    downloads = cache / 'downloads'
    if not cache.is_absolute() or destination.parent != downloads or downloads.is_symlink():
        raise ValueError('Local de cache inesperado para o LibreOffice.')
    downloads.mkdir(exist_ok=True)
    if os.path.lexists(destination):
        if verified(destination):
            return
        raise ValueError('O arquivo existente no cache é inválido e foi preservado.')
    with tempfile.TemporaryDirectory(dir=downloads) as staging:
        for index, url in enumerate(URLS):
            path = Path(staging) / str(index)
            result = subprocess.run([
                '/usr/bin/curl', '--disable', '--silent', '--show-error', '--fail',
                '--location', '--proto', '=https', '--proto-redir', '=https',
                '--connect-timeout', '20', '--max-time', '300', '--max-filesize', str(SIZE),
                '--output', str(path), url,
            ])
            if result.returncode or not verified(path):
                print(f'Fonte {index+1} recusada por falha de download, tamanho ou SHA-256.', flush=True)
                continue
            os.link(path, destination)  # Publish complete bytes only, never replace another file.
            print(f'{DMG} verificado na fonte {index+1}, SHA-256 {SHA256}', flush=True)
            return
    raise ValueError('Nenhuma fonte forneceu o LibreOffice esperado.')


if __name__ == '__main__':
    def cache_path(*args):
        return Path(subprocess.check_output(['brew', '--cache', *args], text=True).strip())
    prepare(cache_path(), cache_path('--cask', 'libreoffice'))
