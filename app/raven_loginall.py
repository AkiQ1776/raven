# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""'Log in to all' for Raven.

Walks every account that has a saved login chosen but isn't signed in, one at a time:
opens it, fills and submits each login step (email, password, 2FA code), and moves on.
Accounts stuck on something a person must do (captcha, phone prompt, wrong password)
are skipped and listed at the end. Accounts not set to stay awake go back to sleep
right after, so memory doesn't pile up.
"""
import json
import sqlite3
from urllib.parse import urlparse

from gi.repository import GLib, Gtk

import raven_fill as F
import raven_providers as P
from raven_rules import on_service_page

POLL_S = 2          # how often to look at the page
STEP_TIMEOUT_S = 45  # max time on one step before calling the account stuck

# Logged-in cookies: Google session cookies, Proton AUTH-/REFRESH- cookies.
LOGIN_COOKIES = ('SID', '__Secure-1PSID', 'SAPISID')

SUBMIT_JS = r"""
(() => {
  const vis = el => el && !el.disabled && el.offsetParent !== null;
  const pick = sels => { for (const s of sels) { const b = [...document.querySelectorAll(s)]
    .find(vis); if (b) return b; } return null; };
  const btn = pick(['#identifierNext button', '#passwordNext button', '#totpNext button',
    'button[type="submit"]', 'input[type="submit"]']);
  if (btn) { btn.click(); return 'clicked'; }
  const f = document.activeElement && document.activeElement.form;
  if (f) { f.requestSubmit ? f.requestSubmit() : f.submit(); return 'submitted'; }
  return 'none';
})()
"""


def logged_in_on_disk(account, data_root):
    db = (data_root / account.info['id'] / 'cookies.sqlite').resolve()
    try:
        names = [r[0] for r in sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)
                 .execute('select name from moz_cookies')]
    except sqlite3.Error:
        return False
    return any(n in LOGIN_COOKIES or n.startswith(('AUTH-', 'REFRESH-')) for n in names)


def in_inbox(account):
    uri = account.view.get_uri() if account.view else ''
    u = urlparse(uri or '')
    if account.info['service'] == 'gmail':
        return u.hostname == 'mail.google.com' and u.path.startswith('/mail/')
    return u.hostname == 'mail.proton.me' and u.path.startswith('/u/')


class LoginAll:
    def __init__(self, app, data_root):
        self.app = app
        self.queue = [a for a in app.accounts
                      if P.saved_login(a.info) and not logged_in_on_disk(a, data_root)]
        self.no_item = [a.info['label'] for a in app.accounts if not P.saved_login(a.info)
                        and not logged_in_on_disk(a, data_root)]
        self.start_account = app.current
        self.ok, self.stuck = [], []
        self.acc = None
        self.timer = 0
        self.dead = {}  # manager key -> why: after a cancel or sign-out, do not ask again

    def start(self):
        if not self.queue:
            msg = 'Every account with a saved login is already signed in.'
            if self.no_item:
                msg += ' No login picked for: ' + ', '.join(self.no_item)
            F._toast('Raven: nothing to log in', msg)
            self.app.login_all_done(self)
            return
        names = sorted({P.ALL[P.saved_login(a.info)[0]].name for a in self.queue})
        F._toast('Raven: logging in', f'{len(self.queue)} accounts, one at a time. '
                 f"Watch for an unlock prompt from {' and '.join(names)}.")
        self.next()

    def next(self):
        prev = self.acc
        if not self.queue:
            return self.finish()
        self.acc = acc = self.queue.pop(0)
        self.creds = None
        self.last_step, self.repeats, self.waited = None, 0, 0
        self.app.show_window(acc)  # wakes it
        if prev is not None and not prev.awake:
            prev.sleep()
        self.app.login_all_status(f"Logging in {acc.info['label']} "
                                  f"({len(self.ok) + len(self.stuck) + 1}/"
                                  f"{len(self.ok) + len(self.stuck) + 1 + len(self.queue)})")
        key, self.item_id = P.saved_login(acc.info)
        self.manager = P.ALL[key]
        if key in self.dead:
            return self.give_up(self.dead[key])
        self.manager.get_login(self.item_id, lambda login, problem:
                               self.got_creds(acc, login, problem))

    def got_creds(self, acc, login, problem):
        if acc is not self.acc:  # stopped while waiting
            return
        if problem:
            if problem.kind in ('missing', 'signed_out', 'locked', 'cancelled', 'timeout'):
                self.dead[self.manager.key] = problem.text
            return self.give_up(problem.text)
        self.creds = login
        self.timer = GLib.timeout_add_seconds(POLL_S, self.poll)

    def poll(self):
        self.timer = 0
        acc = self.acc
        if acc is None or acc.view is None:
            return False
        if in_inbox(acc):
            self.ok.append(acc.info['label'])
            self.next()
            return False
        if not on_service_page(acc.view.get_uri(), acc.service['app_hosts']):
            self.on_step('none')  # somewhere else (company sign-in page): wait, then give up
            return False
        F._js(acc.view, F.DETECT_JS, self.on_step)
        return False

    def on_step(self, step):
        if self.acc is None:
            return
        step = step.strip('"')
        self.waited += POLL_S
        if step == self.last_step and step != 'none':
            self.repeats += 1
        else:
            self.repeats = 0
        self.last_step = step
        # Same step still showing after two submits, or nothing recognizable for too long:
        # something needs a person (captcha, phone prompt, wrong password).
        if self.repeats >= 3 or self.waited >= STEP_TIMEOUT_S * 3:
            return self.give_up('needs you (captcha, phone prompt or wrong password?)')
        if step == 'none' or self.repeats:
            self.timer = GLib.timeout_add_seconds(POLL_S, self.poll)
            return
        if step == 'otp':
            acc = self.acc

            def got_code(code, problem):
                if acc is not self.acc:
                    return
                if problem:
                    return self.give_up('asks for a 2FA code. ' + problem.text)
                self.fill({'otp': code})
            self.manager.get_code(self.item_id, got_code)
            return
        data = {'username': self.creds['username']}
        if step == 'password':
            data['password'] = self.creds['password']
        self.fill(data)

    def fill(self, data):
        view = self.acc.view
        script = F.fill_script(data, self.acc.service['app_hosts'])
        F._js(view, script, lambda _r: GLib.timeout_add(
            400, lambda: (F._js(view, SUBMIT_JS, lambda _s: None), False)[1]))
        self.timer = GLib.timeout_add_seconds(POLL_S + 1, self.poll)

    def give_up(self, why):
        self.stuck.append(f"{self.acc.info['label']}: {why}")
        self.next()

    def finish(self):
        acc = self.acc
        self.acc = None
        if acc is not None and not acc.awake and acc is not self.start_account:
            if self.start_account is not None:
                self.app.show_window(self.start_account)
            acc.sleep()
        self.app.login_all_status(None)
        body = f'{len(self.ok)} signed in.'
        if self.stuck:
            body += ' Needs you: ' + '; '.join(self.stuck)
        if self.no_item:
            body += ' No login picked: ' + ', '.join(self.no_item)
        F._toast('Raven: log in to all finished', body)
        self.app.login_all_done(self)

    def cancel(self):
        if self.timer:
            GLib.source_remove(self.timer)
        self.queue.clear()
        self.stuck.append('stopped by you')
        self.finish()
