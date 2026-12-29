# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""1Password fill for Raven.

Asks the 1Password CLI (`op`, unlocked through the 1Password desktop app's own prompt)
for the login matching the current account's service, then fills whatever the page is
asking for: username, password, or 2FA code. Nothing is stored by Raven except which
1Password item belongs to which tab.
"""
import json
from urllib.parse import urlparse

from gi.repository import Gio, GLib, Gtk, Notify

from raven_rules import on_service_page

# Reports which field the visible login step wants: otp, password, username or none.
DETECT_JS = r"""
(() => {
  const vis = el => el && !el.disabled && !el.readOnly && el.offsetParent !== null
    && el.getBoundingClientRect().width > 0;
  const q = s => [...document.querySelectorAll(s)].filter(vis);
  const otp = q('input[autocomplete="one-time-code"], input[name="totpPin"], input#totp, '
    + 'input[name="totp"], input[id*="otp" i], input[name*="otp" i]');
  if (otp.length) return 'otp';
  if (q('input[type="password"]').length) return 'password';
  if (q('input[type="email"], input[autocomplete="username"], input[name="identifier"], '
    + 'input#username, input[name="username"], input[name="email"]').length) return 'username';
  return 'none';
})()
"""

FILL_JS = r"""
((data) => {
  // Checked inside the page itself: never type a password into any other website.
  if (location.protocol !== 'https:' || !data.hosts.includes(location.hostname)) return 'wrong-site';
  const vis = el => el && !el.disabled && !el.readOnly && el.offsetParent !== null
    && el.getBoundingClientRect().width > 0;
  const q = s => [...document.querySelectorAll(s)].filter(vis);
  const set = (el, value) => {
    if (!el || value == null) return false;
    el.focus();
    const proto = Object.getPrototypeOf(el);
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')
      || Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    setter.set.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  };
  let last = null;
  if (data.otp) {
    last = q('input[autocomplete="one-time-code"], input[name="totpPin"], input#totp, '
      + 'input[name="totp"], input[id*="otp" i], input[name*="otp" i]')[0];
    set(last, data.otp);
  }
  if (data.username) {
    const u = q('input[type="email"], input[autocomplete="username"], input[name="identifier"], '
      + 'input#username, input[name="username"], input[name="email"]')[0];
    if (set(u, data.username)) last = u;
  }
  if (data.password) {
    const p = q('input[type="password"]')[0];
    if (set(p, data.password)) last = p;
  }
  if (last) last.focus();
  return last ? 'ok' : 'nothing';
})(__DATA__)
"""


def _run(args, done):
    """Run `op` without blocking the UI; done(ok, stdout, stderr)."""
    try:
        proc = Gio.Subprocess.new(['op', *args], Gio.SubprocessFlags.STDOUT_PIPE
                                  | Gio.SubprocessFlags.STDERR_PIPE)
    except GLib.Error as e:
        done(False, '', e.message)
        return

    def finish(p, res):
        try:
            _ok, out, err = p.communicate_utf8_finish(res)
        except GLib.Error as e:
            done(False, '', e.message)
            return
        done(p.get_exit_status() == 0, out or '', err or '')

    proc.communicate_utf8_async(None, None, finish)


def _toast(title, body=''):
    try:
        Notify.Notification.new(title, body, 'dialog-password').show()
    except GLib.Error:
        print(f'raven: {title}', flush=True)  # no notification service; titles hold no secrets


def fill_script(data, hosts):
    return FILL_JS.replace('__DATA__', json.dumps({**data, 'hosts': list(hosts)}))


def _js(view, script, done):
    def finish(v, res):
        try:
            val = v.evaluate_javascript_finish(res)
            done(val.to_string() if val is not None else '')
        except GLib.Error:
            done('')
    view.evaluate_javascript(script, -1, None, None, None, finish)


def _matches(item, hosts):
    for u in item.get('urls') or []:
        host = urlparse(u.get('href', '') if '://' in u.get('href', '')
                        else 'https://' + u.get('href', '')).hostname or ''
        if any(host == h or host.endswith('.' + h) for h in hosts):
            return True
    return False


def list_logins(hosts, done):
    """done(items or None, error) with 1Password logins whose URL matches hosts."""
    def listed(ok, out, err):
        if not ok:
            done(None, err.strip()[:200])
            return
        # 1Password can hold several items for one email: keep the most recently updated.
        newest = {}
        for i in json.loads(out or '[]'):
            if not _matches(i, hosts):
                continue
            k = same_login_key(item_name(i))
            if k not in newest or i.get('updated_at', '') > newest[k].get('updated_at', ''):
                newest[k] = i
        done(list(newest.values()), '')
    _run(['item', 'list', '--categories', 'Login', '--format', 'json'], listed)


def same_login_key(name):
    """'User@proton.me' and 'user' count as the same login."""
    return (name or '').strip().lower().split('@')[0]


def item_name(item):
    return item.get('additional_information') or item.get('title') or '?'


def fill(app, account, anchor, pick=False):
    """Entry point for the toolbar button. pick=True always shows the login chooser."""
    view = account.view
    hosts = account.service['app_hosts']
    if not on_service_page(view.get_uri(), hosts):
        _toast('Raven: not a ' + account.service['name'] + ' sign-in page, nothing filled')
        return

    def got_need(need):
        need = need.strip('"')
        if need == 'none':
            if pick:
                choose('none')  # just (re)assign the login for this tab
                return
            _toast('Raven: no login field here')
            return
        item_id = account.info.get('op_item')
        if item_id and not pick:
            fetch(item_id, need)
        else:
            choose(need)

    def choose(need):
        def listed(items, err):
            if items is None:
                _toast('1Password: could not list logins', err)
                return
            if not items:
                _toast('1Password: no saved login for ' + account.service['name'])
                return
            if len(items) == 1 and not pick:
                remember(items[0])
                fetch(items[0]['id'], need)
                return
            # Logins not yet used by another tab come first; used ones say which tab.
            used = {a.info.get('op_item'): a.info['label'] for a in app.accounts
                    if a is not account and a.info.get('op_item')}
            items.sort(key=lambda i: (i['id'] in used, item_name(i).lower()))
            menu = Gtk.Menu()
            for it in items:
                text = item_name(it)
                if it['id'] in used:
                    text += f"   (in tab {used[it['id']]})"
                if it['id'] == account.info.get('op_item'):
                    text = '✓ ' + text
                mi = Gtk.MenuItem(label=text)
                mi.connect('activate', lambda _m, i=it: (remember(i), fetch(i['id'], need)))
                menu.append(mi)
            menu.show_all()
            menu.popup_at_widget(anchor, Gdk_gravity('SOUTH_WEST'), Gdk_gravity('NORTH_WEST'),
                                 None)
        list_logins(account.service['hosts'], listed)

    def remember(item):
        account.info['op_item'] = item['id']
        # Tabs still named after the service get the login's address as their name.
        if account.info['label'] in (account.service['name'], 'Proton', 'Gmail'):
            app.relabel(account, item_name(item))
        app.persist()

    def fetch(item_id, need):
        if need == 'none':
            return
        if need == 'otp':
            _run(['item', 'get', item_id, '--otp'],
                 lambda ok, out, err: inject({'otp': out.strip()}) if ok and out.strip()
                 else _toast('1Password: no 2FA code saved in this login'))
            return

        def got(ok, out, err):
            if not ok:
                account.info.pop('op_item', None)  # item gone or renamed: ask again next time
                app.persist()
                _toast('1Password: could not read the login', err.strip()[:200])
                return
            fields = {f.get('id') or f.get('label'): f.get('value')
                      for f in json.loads(out or '[]')}
            data = {'username': fields.get('username')}
            if need == 'password':
                data['password'] = fields.get('password')
            inject(data)
        _run(['item', 'get', item_id, '--fields', 'label=username,label=password',
              '--reveal', '--format', 'json'], got)

    def inject(data):
        script = fill_script(data, hosts)
        _js(view, script, lambda r: None if 'ok' in r else _toast('Raven: nothing to fill'))

    _js(view, DETECT_JS, got_need)


def Gdk_gravity(name):
    from gi.repository import Gdk
    return getattr(Gdk.Gravity, name)
