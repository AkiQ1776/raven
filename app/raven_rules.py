# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Raven's decisions that need no window: which links stay inside, safe file names, codes."""
import os
import re
import unicodedata
from urllib.parse import parse_qs, urlparse

CODE_WORDS = re.compile(r'code|verif|otp|one[- ]time|passcode|\bpin\b|2fa|two[- ]factor|sign[- ]?in|log[- ]?in|'
                        r'confirm|security|c[oó]digo|verifica', re.I)


def find_code(*texts):
    """A sign-in / verification code in an email's subject or preview, or None."""
    text = ' '.join(t for t in texts if t)
    if not CODE_WORDS.search(text):
        return None
    m = re.search(r'\bG-(\d{6})\b', text)  # Google's own format
    if m:
        return m.group(1)
    for size in (6, 5, 7, 8, 4):
        for m in re.finditer(r'(?<![\d#/.,:-])(\d{%d}|\d{3} \d{3})(?![\d/.,:%%-])' % size, text):
            code = m.group(1).replace(' ', '')
            if size == 4 and re.fullmatch(r'(19|20)\d\d', code):
                continue  # a year
            return code
    m = re.search(r'\b(?=[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z])[A-Z0-9]{3,4}-?[A-Z0-9]{3,4}\b', text)
    return m.group(0) if m else None


def unread_from_title(title):
    m = re.search(r'\((\d+)\)', title or '')
    return int(m.group(1)) if m else 0


def unwrap(uri):
    """Real target of a Gmail/Google redirect link (google.com/url?q=...)."""
    try:
        u = urlparse(uri)
        host = u.hostname or ''
        if (host == 'google.com' or host.endswith('.google.com')) and u.path == '/url':
            q = parse_qs(u.query)
            target = (q.get('q') or q.get('url') or [None])[0]
            if target and urlparse(target).scheme in ('http', 'https'):
                return target
    except ValueError:
        pass
    return uri


def on_service_page(uri, hosts):
    """True only for an https page on exactly one of these hosts."""
    try:
        u = urlparse(uri or '')
        return u.scheme == 'https' and u.hostname in hosts
    except ValueError:
        return False


def stays_inside(uri, hosts):
    """Clicked links stay in the app only for the mail/calendar/login pages themselves."""
    return (uri or '').startswith(('about:', 'blob:', 'data:')) or on_service_page(uri, hosts)


def safe_name(suggested):
    """An attachment name with no folders, control or direction-flipping characters."""
    name = os.path.basename((suggested or '').replace('\\', '/'))
    name = ''.join(c for c in name if unicodedata.category(c)[0] != 'C').strip().lstrip('.')
    stem, ext = os.path.splitext(name)
    ext = ext.encode()[:20].decode(errors='ignore')
    stem = stem.encode()[:180].decode(errors='ignore')  # file systems allow 255 bytes
    return (stem + ext) or 'attachment'


def free_path(folder, name):
    """folder/name, numbered if that file already exists."""
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 1
    while os.path.lexists(path):
        n += 1
        path = os.path.join(folder, f'{stem}-{n}{ext}')
    return path
