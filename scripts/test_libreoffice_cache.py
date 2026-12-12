from pathlib import Path
import hashlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import cache_libreoffice as cache


class OfficeCacheTests(unittest.TestCase):
    def setUp(self):
        quiet = patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = self.root / 'downloads' / ('a' * 64 + '--' + cache.DMG)
        self.payload = b'validated'
        for key, value in [('SIZE', len(self.payload)), ('SHA256', hashlib.sha256(self.payload).hexdigest())]:
            manager = patch.object(cache, key, value)
            manager.start()
            self.addCleanup(manager.stop)

    def transfer(self, replies):
        def download(command):
            path = Path(command[command.index('--output')+1])
            self.assertIn(command[-1], cache.URLS)
            for flag in ('--proto', '--proto-redir'):
                self.assertEqual(command[command.index(flag)+1], '=https')
            status, data = replies.pop(0)
            path.write_bytes(data)
            return subprocess.CompletedProcess(command, status)
        return patch.object(subprocess, 'run', side_effect=download)

    def test_only_verified_mirror_is_published_and_reused(self):
        with self.transfer([(0, b'bad-bytes'), (7, self.payload), (0, self.payload)]) as fetch:
            cache.prepare(self.root, self.target)
            cache.prepare(self.root, self.target)
            self.assertEqual(fetch.call_count, 3)
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_invalid_mirrors_publish_nothing(self):
        with self.transfer([(0, b'wrong'), (0, b'bad-bytes'), (1, self.payload)]):
            with self.assertRaises(ValueError):
                cache.prepare(self.root, self.target)
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_existing_or_redirected_cache_is_not_replaced(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b'other')
        with self.assertRaises(ValueError):
            cache.prepare(self.root, self.target)
        self.assertEqual(self.target.read_bytes(), b'other')
        link = self.target.parent / cache.DMG
        link.symlink_to(self.target)
        with self.assertRaises(ValueError):
            cache.prepare(self.root, link)
        self.assertTrue(link.is_symlink())
        with self.assertRaises(ValueError):
            cache.prepare(self.root, self.root / cache.DMG)

    def test_different_release_keeps_default_homebrew_behavior(self):
        with self.transfer([]) as fetch:
            cache.prepare(self.root, self.target.with_name('LibreOffice_next_MacOS_aarch64.dmg'))
            fetch.assert_not_called()
        self.assertFalse(self.target.parent.exists())
