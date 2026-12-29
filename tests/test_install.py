# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs the installer in a throwaway home folder with fake package tools. Needs no network."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class Installer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / 'home with space'
        self.fake = Path(self.tmp.name) / 'bin'
        self.home.mkdir()
        self.fake.mkdir()
        # Every package looks missing; sudo only records that it was called.
        for name in ('pacman', 'dpkg-query', 'rpm'):
            self.script(name, 'exit 1')
        self.script('sudo', f'touch "{self.tmp.name}/sudo-ran"')

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, name, body):
        path = self.fake / name
        path.write_text(f'#!/bin/sh\n{body}\n')
        path.chmod(0o755)

    def run_script(self, script, *args, release='ID=arch'):
        osr = Path(self.tmp.name) / 'os-release'
        osr.write_text(release + '\n')
        env = {'HOME': str(self.home), 'PATH': f'{self.fake}:/usr/bin:/bin',
               'RAVEN_OS_RELEASE': str(osr)}
        return subprocess.run(['bash', str(ROOT / script), *args], env=env, text=True,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=60)

    def test_lists_packages_and_installs_nothing_without_consent(self):
        for release, package in (('ID=arch', 'webkit2gtk-4.1'),
                                 ('ID=ubuntu\nID_LIKE=debian', 'gir1.2-webkit2-4.1'),
                                 ('ID=nobara\nID_LIKE=fedora', 'webkit2gtk4.1'),
                                 ('ID=plan9', '--skip-deps')):
            result = self.run_script('install.sh', release=release)
            self.assertEqual(result.returncode, 1, release)
            self.assertIn(package, result.stdout)
        self.assertFalse((Path(self.tmp.name) / 'sudo-ran').exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_install_and_uninstall(self):
        self.assertEqual(self.run_script('install.sh', '--skip-deps', '--autostart').returncode, 0)
        app = self.home / '.local/share/raven'
        self.assertTrue(os.access(app / 'raven.py', os.X_OK))
        self.assertTrue((app / 'raven_rules.py').exists())
        autostart = (self.home / '.config/autostart/raven.desktop').read_text()
        self.assertIn(f'Exec=env RAVEN_HIDDEN=1 "{app}/raven.py"', autostart)
        (app / 'accounts').mkdir()
        self.assertEqual(self.run_script('uninstall.sh').returncode, 0)
        self.assertFalse((app / 'raven.py').exists())
        self.assertTrue((app / 'accounts').exists())
        self.assertEqual(self.run_script('uninstall.sh', '--everything').returncode, 0)
        self.assertFalse(app.exists())


if __name__ == '__main__':
    unittest.main()
