import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import cache_libreoffice as office


class OfficeCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old = self.root / 'existing'
        self.old.mkdir()
        self.cask = dict(token='libreoffice', version='26.8.3', sha256=office.ARM64_SHA256)
        for manager in (patch.dict(os.environ, RUNNER_TEMP=temp.name, HOMEBREW_CACHE=str(self.old)),
                        patch('builtins.print')):
            manager.start()
            self.addCleanup(manager.stop)

    def metadata(self, args, *, env):
        self.assertEqual(args, ['brew', 'info', '--json=v2', '--cask', 'libreoffice'])
        self.cache = Path(env['HOMEBREW_CACHE'])
        self.assertEqual(self.cache.parent, self.root)
        self.assertNotEqual(self.cache, self.old)
        self.assertEqual(list(self.cache.iterdir()), [])
        return json.dumps({'casks': [self.cask]}).encode()

    def attempt(self, error=None):
        with patch.object(subprocess, 'check_output', side_effect=self.metadata), \
                patch.object(subprocess, 'run', side_effect=error) as brew:
            self.brew = brew
            office.install()
            brew.assert_called_once_with(['brew', 'install', '--cask', 'libreoffice'],
                                         env=dict(os.environ, HOMEBREW_CACHE=str(self.cache)), check=True)
        self.assertFalse(self.cache.exists())
        self.assertTrue(self.old.is_dir())
        self.assertEqual(os.environ['HOMEBREW_CACHE'], str(self.old))

    def test_current_catalog_and_install_share_a_fresh_cache(self):
        self.attempt()

    def test_superseded_or_unchecked_hash_is_refused_before_install(self):
        for digest in ('de943203795e5057785f65515063e2db5eb60b0bb6d8e2534fec59e5cc5fb988',
                       'no_check', '0' * 64):
            self.cask['sha256'] = digest
            with self.assertRaises(ValueError):
                self.attempt()
            self.brew.assert_not_called()

    def test_new_version_keeps_homebrew_integrity_check(self):
        self.cask.update(version='26.8.4', sha256='2' * 64)
        self.attempt()

    def test_failed_install_is_not_retried_without_integrity_checks(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.attempt(subprocess.CalledProcessError(1, 'brew'))
        self.assertEqual(self.brew.call_count, 1)
        self.assertTrue(self.old.is_dir())
        self.assertFalse(self.cache.exists())
