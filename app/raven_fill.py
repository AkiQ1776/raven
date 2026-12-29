# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sign-in filling for Raven.

Asks a password manager (see raven_providers) for the login matching the current account's
service, then fills whatever the page is asking for: username, password, or 2FA code. Nothing
is stored by Raven except which item belongs to which tab.
"""
import json

from gi.repository import GLib, Gtk, Notify

import raven_providers as P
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


def fill(app, account, anchor, pick=False, chosen=None):
    """Fill the sign-in step on the page. pick=True always shows the login chooser.

    chosen: the manager picked in the key button's list; this tab uses it from then on.
    """
    view = account.view
    hosts = account.service['app_hosts']
    if not on_service_page(view.get_uri(), hosts):
        _toast('Raven: not a ' + account.service['name'] + ' sign-in page, nothing filled')
        return

    def got_need(need):
        need = need.strip('"')
        if need == 'none' and not pick:  # with pick: just (re)assign the login for this tab
            _toast('Raven: no login field here')
            return
        if not P.installed():
            app.open_setup()
            return
        if chosen is not None:
            item_id = P.login_in(account.info, chosen.key)
            if item_id and not pick:
                P.switch_login(account.info, chosen.key)
                app.persist()
                fetch(chosen, item_id, need)
            else:
                choose(chosen, need)
            return
        saved = P.saved_login(account.info)
        if saved and not pick:
            manager = P.ALL[saved[0]]
            if manager.available():
                fetch(manager, saved[1], need)
            else:
                _toast(f'Raven: {manager.name} is not installed',
                       "This tab's login is saved there. Click the key to pick another.")
            return
        first = P.ALL[saved[0]] if saved and P.ALL[saved[0]].available() else None
        choose(first or P.default(app.settings), need)

    def choose(manager, need):
        def listed(items, problem):
            # The key button's list already offered the other managers.
            others = [] if chosen else [p for p in P.installed() if p is not manager]
            if problem:
                _toast(f'{manager.name}: could not list logins', problem.text)
                if problem.kind == 'signed_out' and manager.key in ('bw', 'pass'):
                    app.open_setup(manager.key)
                    return
                items = []
            else:
                items = P.newest_per_name(items)
                if not items:
                    _toast(f"{manager.name}: no saved login for {account.service['name']}")
            own = [i for i in items
                   if P.same_login_key(i['name']) == P.same_login_key(account.info['label'])]
            if (len(items) == 1 or len(own) == 1) and not pick:
                item = (own or items)[0]
                remember(manager, item)
                fetch(manager, item['id'], need)
                return
            if not items and not others:
                return
            # Logins not yet used by another tab come first; used ones say which tab.
            used = {P.saved_login(a.info): a.info['label'] for a in app.accounts
                    if a is not account and P.saved_login(a.info)}
            current = P.saved_login(account.info)
            items.sort(key=lambda i: ((manager.key, i['id']) in used, i['name'].lower()))
            menu = Gtk.Menu()
            for it in items:
                label = it['name'] or '?'
                if (manager.key, it['id']) in used:
                    label += f"   (in tab {used[manager.key, it['id']]})"
                if current == (manager.key, it['id']):
                    label = '✓ ' + label
                mi = Gtk.MenuItem(label=label)
                mi.connect('activate', lambda _m, i=it: (remember(manager, i),
                                                         fetch(manager, i['id'], need)))
                menu.append(mi)
            if others:  # asked only when clicked, so only that manager asks to unlock
                if items:
                    menu.append(Gtk.SeparatorMenuItem())
                for other in others:
                    mi = Gtk.MenuItem(label=f'Logins in {other.name}…')
                    mi.connect('activate', lambda _m, o=other: choose(o, need))
                    menu.append(mi)
            menu.show_all()
            app.login_menu = menu  # keep a reference while it is open
            menu.popup_at_widget(anchor, Gdk_gravity('SOUTH_WEST'), Gdk_gravity('NORTH_WEST'),
                                 None)
        manager.list_logins(account.service['hosts'], listed)

    def remember(manager, item):
        P.switch_login(account.info, manager.key)
        P.remember_login(account.info, manager.key, item['id'])
        # Tabs still named after the service get the login's address as their name.
        if account.info['label'] in (account.service['name'], 'Proton', 'Gmail') and item['name']:
            app.relabel(account, item['name'])
        app.persist()

    def fetch(manager, item_id, need):
        if need == 'none':
            return
        if need == 'otp':
            manager.get_code(item_id, lambda code, problem: _toast(problem.text) if problem
                             else inject({'otp': code}))
            return

        def got(login, problem):
            if problem:
                if problem.kind == 'no_item':  # gone: ask again next time
                    account.info.pop('login', None)
                    account.info.pop('op_item', None)
                    app.persist()
                _toast(f'{manager.name}: could not read the login', problem.text)
                if problem.kind == 'signed_out' and manager.key in ('bw', 'pass'):
                    app.open_setup(manager.key)
                return
            data = {'username': login['username']}
            if need == 'password':
                data['password'] = login['password']
            inject(data)
        manager.get_login(item_id, got)

    def inject(data):
        if account.view is not view:  # the tab went to sleep or was removed meanwhile
            return
        script = fill_script(data, hosts)
        _js(view, script, lambda r: None if 'ok' in r else _toast('Raven: nothing to fill'))

    _js(view, DETECT_JS, got_need)


def master_password_dialog(window, done):
    """Masked box for Bitwarden's master password; done(password, or None if cancelled)."""
    dlg = Gtk.Dialog(title='Unlock Bitwarden', transient_for=window, modal=True)
    dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Unlock', Gtk.ResponseType.OK)
    dlg.set_default_response(Gtk.ResponseType.OK)
    box = dlg.get_content_area()
    box.set_spacing(8)
    box.set_border_width(12)
    box.add(Gtk.Label(label='Bitwarden master password:', xalign=0))
    entry = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD,
                      activates_default=True, width_chars=32)
    box.add(entry)

    def respond(_d, response):
        password = entry.get_text() if response == Gtk.ResponseType.OK else None
        entry.set_text('')
        dlg.destroy()
        done(password or None)

    dlg.connect('response', respond)
    dlg.show_all()
    dlg.present()


def Gdk_gravity(name):
    from gi.repository import Gdk
    return getattr(Gdk.Gravity, name)
