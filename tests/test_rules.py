# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))
import raven_rules as r  # noqa: E402

HOSTS = ('mail.proton.me', 'account.proton.me')


class Links(unittest.TestCase):
    def test_only_exact_https_hosts_stay(self):
        self.assertTrue(r.stays_inside('https://mail.proton.me/u/0/inbox', HOSTS))
        self.assertTrue(r.stays_inside('about:blank', HOSTS))
        for bad in ('http://mail.proton.me/', 'https://proton.me.evil.example/',
                    'https://evil.example/?mail.proton.me', 'https://mail.proton.me@evil.example/',
                    'file:///etc/passwd', 'https://[broken', '', None):
            self.assertFalse(r.stays_inside(bad, HOSTS), bad)

    def test_unwrap_google_redirect_only(self):
        self.assertEqual(r.unwrap('https://www.google.com/url?q=https://example.org/a'),
                         'https://example.org/a')
        for same in ('https://evilgoogle.com/url?q=https://example.org',
                     'https://www.google.com/url?q=javascript:alert(1)'):
            self.assertEqual(r.unwrap(same), same)


class Files(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(r.safe_name('../../.bashrc'), 'bashrc')
        self.assertEqual(r.safe_name('..\\..\\a.txt'), 'a.txt')
        self.assertEqual(r.safe_name('photo\u202egpj.exe\n'), 'photogpj.exe')
        self.assertEqual(r.safe_name('..'), 'attachment')
        self.assertEqual(r.safe_name(None), 'attachment')
        long = r.safe_name('é' * 400 + '.pdf')
        self.assertTrue(long.endswith('.pdf') and len(long.encode()) <= 200)

    def test_free_path_never_reuses(self):
        with tempfile.TemporaryDirectory() as d:
            first = r.free_path(d, 'a.txt')
            open(first, 'w').close()
            self.assertEqual(r.free_path(d, 'a.txt'), os.path.join(d, 'a-2.txt'))


class Mail(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(r.find_code('Your verification code', '493 201'), '493201')
        self.assertEqual(r.find_code('G-123456 is your code'), '123456')
        self.assertIsNone(r.find_code('Lunch at 123456'))
        self.assertIsNone(r.find_code('Security news 2026'))

    def test_unread(self):
        self.assertEqual(r.unread_from_title('(7) Inbox | Proton Mail'), 7)
        self.assertEqual(r.unread_from_title(None), 0)


if __name__ == '__main__':
    unittest.main()
