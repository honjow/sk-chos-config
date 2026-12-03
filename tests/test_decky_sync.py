import hashlib
import os
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'src/chimeraos-addon/bin/sk-decky-sync'
decky = runpy.run_path(str(SCRIPT))
STABLE = '<script defer="defer" src="/libraries/libraries~abc.js"></script><script defer src="/library.js"></script>'
BETA = '<link rel="modulepreload" href="/chunk~a.js"><script type="module" src="/library.js?v=1"></script>'


class TestDeckySync(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.steam = self.root / 'Steam'
        self.index = self.steam / 'steamui/index.html'
        self.index.parent.mkdir(parents=True)
        self.services = self.root / 'homebrew/services'
        self.bundles = self.root / 'bundles'
        self.settings = self.services.parent / 'settings.json'
        self.settings.parent.mkdir()
        self.settings.write_text('leave me alone')
        self.restarts = []
        self.versions = {'webpack': 'v3.3.1', 'esm': 'v4.0.0-pre1'}
        for slot, version in self.versions.items():
            dst = self.bundles / slot
            dst.mkdir(parents=True)
            (dst / 'PluginLoader').write_text(slot)
            (dst / '.loader.version').write_text(version)
            (dst / '.loader.sha256').write_text(hashlib.sha256(slot.encode()).hexdigest())

    def read_marker(self):
        return (self.services / '.loader.version').read_text().strip()

    def sync(self, restart=None):
        return decky['sync'](self.steam, self.services, self.bundles,
                             restart or (lambda: self.restarts.append(True)))

    def test_first_install_waits_and_switches_both_ways(self):
        self.assertFalse(self.sync())
        self.assertFalse(self.services.exists())
        for html, version in ((STABLE, 'v3.3.1'), (BETA, 'v4.0.0-pre1'), (STABLE, 'v3.3.1')):
            self.index.write_text(html)
            self.assertTrue(self.sync())
            self.assertEqual(self.read_marker(), version)
            self.assertFalse(self.sync())
        self.assertEqual(len(self.restarts), 3)
        self.assertEqual(self.settings.read_text(), 'leave me alone')

    def test_unknown_or_missing_bundle_preserves_install(self):
        self.index.write_text(STABLE)
        self.sync()
        for html in ('', STABLE + BETA, BETA.replace('modulepreload', 'preload')):
            self.index.write_text(html)
            self.assertFalse(self.sync())
        self.index.write_text(BETA)
        self.bundles.rename(self.root / 'old')
        self.assertFalse(self.sync())
        self.assertEqual(self.read_marker(), 'v3.3.1')
        self.assertEqual(len(self.restarts), 1)

    def test_corrupt_asset_does_not_replace_existing_loader(self):
        self.index.write_text(STABLE)
        self.sync()
        (self.bundles / 'esm/PluginLoader').write_text('error page')
        self.index.write_text(BETA)
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            self.sync()
        self.assertEqual(self.read_marker(), 'v3.3.1')
        self.assertEqual((self.services / 'PluginLoader').read_text(), 'webpack')

    def test_restart_failure_rolls_back(self):
        self.index.write_text(STABLE)
        self.sync()
        self.index.write_text(BETA)
        def restart():
            if (self.services / 'PluginLoader').read_text() == 'esm':
                raise subprocess.CalledProcessError(1, 'systemctl')
            self.restarts.append(True)
        with self.assertRaises(subprocess.CalledProcessError):
            self.sync(restart)
        self.assertEqual(self.read_marker(), 'v3.3.1')
        self.assertEqual((self.services / 'PluginLoader').read_text(), 'webpack')
        self.assertEqual(len(self.restarts), 2)

    def test_interrupted_version_marker_is_repaired_without_restart(self):
        self.index.write_text(STABLE)
        self.sync()
        (self.services / '.loader.version').unlink()
        self.assertFalse(self.sync())
        self.assertEqual(self.read_marker(), 'v3.3.1')
        self.assertEqual(len(self.restarts), 1)

    def test_disabled_or_different_user_does_not_touch_home(self):
        main = decky['main']
        with patch.object(os, 'geteuid', return_value=1000), \
                patch.dict(main.__globals__, {'enabled': lambda: False}), \
                patch.object(subprocess, 'check_output') as check:
            self.assertEqual(main(), 0)
            check.assert_not_called()
        with patch.object(os, 'geteuid', return_value=1000), \
                patch.dict(main.__globals__, {'enabled': lambda: True}), \
                patch.object(subprocess, 'check_output', return_value='/home/another/homebrew/services'):
            self.assertEqual(main(), 0)

    @unittest.skipUnless(os.environ.get('DECKY_STEAM_FIXTURES'), 'Valve packages not supplied')
    def test_valve_frontends(self):
        fixtures = Path(os.environ['DECKY_STEAM_FIXTURES'])
        for file, slot in [('stable.html', 'webpack'), ('beta.html', 'esm'), ('stable.html', 'webpack')]:
            self.index.write_bytes((fixtures / file).read_bytes())
            self.assertTrue(self.sync())
            self.assertEqual(self.read_marker(), self.versions[slot])


if __name__ == '__main__':
    unittest.main()
