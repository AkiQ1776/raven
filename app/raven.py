#!/usr/bin/python3
# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Raven: a lightweight multi-account mail wrapper (Proton Mail + Gmail) on WebKitGTK.

Each account lives in its own tab with its own walled-off storage (cookies, cache,
local data) and its own sandboxed web process. Attachments never open automatically:
they land in a quarantine folder without execute permission.
"""
import json
import os
import signal
import sys
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('WebKit2', '4.1')
gi.require_version('AyatanaAppIndicator3', '0.1')
gi.require_version('Notify', '0.7')
from gi.repository import Gtk, Gdk, GLib, Gio, WebKit2, AyatanaAppIndicator3 as AI, Notify  # noqa: E402
import raven_fill  # noqa: E402
import raven_providers as providers  # noqa: E402
from raven_rules import (find_code, free_path, safe_name, stays_inside, unread_from_title,  # noqa: E402
                         unwrap)
import raven_loginall  # noqa: E402
import raven_setup  # noqa: E402
import raven_toast  # noqa: E402
import raven_tray  # noqa: E402

SETTINGS = Path(GLib.get_user_config_dir()) / 'raven' / 'settings.json'

# Newest unread email in the visible list: sender, subject and its own address.
NEWEST_JS = r'''
const g = document.querySelector('tr.zA.zE');
if (g) {
  const t = g.querySelector('[data-legacy-thread-id]');
  const id = t && t.getAttribute('data-legacy-thread-id');
  return {from: (g.querySelector('.yW [email]') || {}).textContent || '',
          subject: (g.querySelector('.bog') || {}).textContent || '', id,
          snippet: (g.querySelector('.y2') || {}).textContent || '',
          url: id ? location.origin + location.pathname + '#inbox/' + id : null};
}
const p = [...document.querySelectorAll('[data-element-id]')].find(x => x.classList.contains('unread'));
if (p) {
  const id = p.getAttribute('data-element-id');
  const base = (location.pathname.match(/^\/u\/\d+/) || ['/u/0'])[0];
  return {from: (p.querySelector('[data-testid*=sender]') || {}).textContent || '',
          subject: (() => { const s = p.querySelector('[data-testid*=subject]');
                            if (!s) return '';
                            const t = s.querySelector('[title]');
                            return ((t && t.getAttribute('title')) || s.textContent)
                              .replace(/^\s*\[\d+\]\s*\d+ messages? in conversation\s*/i, '').trim(); })(), id,
          snippet: (p.querySelector('[data-testid*=preview], [data-testid*=snippet]') || {}).textContent || '',
          url: location.origin + base + '/inbox/' + id};
}
return null;
'''

# Open one email in the page without reloading the whole app.
OPEN_JS = r'''
if (location.hostname === 'mail.google.com') { location.hash = 'inbox/' + id; return 'hash'; }
const row = document.querySelector('[data-element-id="' + CSS.escape(id) + '"]');
if (row) { row.click(); return 'click'; }
location.href = url; return 'load';
'''


def load_settings():
    try:
        return json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}


def save_settings(s):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(s, indent=2))

APP_ID = 'io.github.akiq1776.Raven'
HERE = Path(__file__).resolve().parent
DATA = Path(GLib.get_user_data_dir()) / 'raven'
CACHE = Path(GLib.get_user_cache_dir()) / 'raven'
CONFIG = Path(GLib.get_user_config_dir()) / 'raven' / 'accounts.json'
QUARANTINE = Path.home() / 'Downloads' / 'Raven Quarantine'
ICON = HERE / 'raven.png'
DING = HERE / 'message-new-email.oga'  # KMail's default new-mail sound (KDE Ocean, CC-BY-SA-4.0)

SERVICES = {
    'proton': {
        'name': 'Proton Mail',
        'url': 'https://mail.proton.me/',
        'calendar': 'https://calendar.proton.me/',
        'hosts': ('proton.me',),
        'app_hosts': ('mail.proton.me', 'calendar.proton.me', 'account.proton.me'),
    },
    'gmail': {
        'name': 'Gmail',
        # Straight to the sign-in page (signed-in accounts get redirected to the inbox),
        # skipping Google's marketing page whose "Sign in" opens a new window.
        'url': 'https://accounts.google.com/ServiceLogin?service=mail'
               '&continue=https%3A%2F%2Fmail.google.com%2Fmail%2F',
        'calendar': 'https://calendar.google.com/calendar/',
        'hosts': ('google.com', 'gmail.com', 'googleusercontent.com', 'gstatic.com'),
        'app_hosts': ('mail.google.com', 'accounts.google.com', 'calendar.google.com'),
    },
}

DEFAULT_ACCOUNTS = [
    {'id': 'proton-1', 'service': 'proton', 'label': 'Proton'},
    {'id': 'gmail-1', 'service': 'gmail', 'label': 'Gmail'},
]


def open_external(uri):
    uri = unwrap(uri)  # never logged: links can carry sign-in and reset tokens
    # Outside links go to the default browser, never handled here.
    if uri.startswith(('https:', 'http:', 'mailto:')):
        Gio.AppInfo.launch_default_for_uri(uri, None)


def private_dir(path):
    """Make a folder only this user can open (it holds sign-in cookies or mail files)."""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)


def remove_account_files(account_id):
    for base in (DATA / 'accounts', CACHE / 'accounts'):
        shutil.rmtree(base / account_id, ignore_errors=True)


def load_accounts():
    try:
        accounts = json.loads(CONFIG.read_text())
        if accounts:
            return accounts
    except ValueError:
        CONFIG.replace(CONFIG.with_suffix('.json.bad'))  # keep the damaged list
    except OSError:
        pass
    save_accounts(DEFAULT_ACCOUNTS)
    return list(DEFAULT_ACCOUNTS)


def save_accounts(accounts):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(accounts, indent=2))


class Account:
    """One walled-off mailbox: own storage, own sandboxed web process, own tab."""

    def __init__(self, app, info):
        self.app = app
        self.info = info
        self.service = SERVICES[info['service']]
        self.unread = 0

        data_dir = DATA / 'accounts' / info['id']
        cache_dir = CACHE / 'accounts' / info['id']
        data_dir.mkdir(parents=True, exist_ok=True)
        manager = WebKit2.WebsiteDataManager(
            base_data_directory=str(data_dir), base_cache_directory=str(cache_dir))
        self.context = WebKit2.WebContext.new_with_website_data_manager(manager)
        self.context.set_sandbox_enabled(True)  # bubblewrap + seccomp around the web process
        self.context.set_cache_model(WebKit2.CacheModel.DOCUMENT_BROWSER)
        self.context.get_cookie_manager().set_persistent_storage(
            str(data_dir / 'cookies.sqlite'), WebKit2.CookiePersistentStorage.SQLITE)
        self.context.get_cookie_manager().set_accept_policy(
            WebKit2.CookieAcceptPolicy.NO_THIRD_PARTY)
        self.context.connect('download-started', self.on_download)

        # The tab page is a box; the web view inside can be swapped out to put the account to sleep.
        self.page = Gtk.Box()
        self.label = Gtk.Label(label=info['label'])
        self.loaded = False
        self.sleep_timer = 0
        self.view = None  # created only when the account wakes, so sleepers cost no process
        self.cal_view = None  # calendar: same login and walls, made on first use
        self.mode = 'mail'
        self.placeholder = Gtk.Label(label='💤 Asleep. Opening…')
        self.page.pack_start(self.placeholder, True, True, 0)
        self.placeholder.show()
        if self.awake:
            self.wake()
        self.refresh_label()

    @property
    def awake(self):
        # Awake accounts always run: notifications + badge. Others sleep until opened.
        return self.info.get('awake', True)

    def wake(self):
        if self.sleep_timer:
            GLib.source_remove(self.sleep_timer)
            self.sleep_timer = 0
        if not self.loaded:
            self.loaded = True
            self.load_time = time.monotonic()
            if self.placeholder.get_parent():
                self.page.remove(self.placeholder)
            self.view = self.make_view()
            self.page.pack_start(self.view, True, True, 0)
            self.view.show()
            self.view.load_uri(self.service['url'])
            self.refresh_label()

    def sleep(self):
        self.sleep_timer = 0
        if not self.loaded or self.awake:
            return False
        if self.cal_view is not None:
            self.page.remove(self.cal_view)
            self.cal_view.destroy()
            self.cal_view = None
        self.mode = 'mail'
        self.page.remove(self.view)
        self.view.destroy()  # its web process exits, freeing the memory
        self.view = None
        self.page.pack_start(self.placeholder, True, True, 0)
        self.placeholder.show()
        self.loaded = False
        self.unread = 0
        self.refresh_label()
        self.app.update_badge()
        return False

    def show_mode(self, mode):
        """Switch this account between its mailbox and its calendar."""
        self.wake()
        if mode == 'calendar' and self.cal_view is None:
            self.cal_view = self.make_view(related=self.view)  # shares the login session
            self.page.pack_start(self.cal_view, True, True, 0)
            self.cal_view.load_uri(self.service['calendar'])
        self.mode = mode
        if self.cal_view is not None:
            self.cal_view.set_visible(mode == 'calendar')
        self.view.set_visible(mode == 'mail')
        self.app.sync_nav()

    @property
    def shown_view(self):
        return self.cal_view if self.mode == 'calendar' else self.view

    def schedule_sleep(self, minutes=10):
        if self.awake or not self.loaded or self.sleep_timer:
            return
        self.sleep_timer = GLib.timeout_add_seconds(minutes * 60, self.sleep)

    def refresh_label(self):
        text = self.info['label']
        if self.unread > 0:
            text += f' ({self.unread})'
        if not self.awake:
            text = '💤 ' + text
        self.label.set_text(text)
        if getattr(self.app, 'header', None) is not None:
            self.app.refresh_header()

    def make_view(self, related=None):
        if related is not None:
            view = WebKit2.WebView(related_view=related)
        else:
            view = WebKit2.WebView(web_context=self.context)
        s = view.get_settings()
        s.set_enable_developer_extras(False)
        s.set_javascript_can_open_windows_automatically(False)
        s.set_enable_webrtc(False)
        s.set_enable_media_stream(False)
        s.set_enable_webgl(False)
        s.set_enable_back_forward_navigation_gestures(False)
        s.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
        view.connect('decide-policy', self.on_policy)
        view.connect('button-press-event', self.on_mouse_button)
        view.connect('create', self.on_create)
        view.get_back_forward_list().connect('changed', lambda *_: self.app.sync_nav())
        view.connect('permission-request', self.on_permission)
        view.connect('context-menu', self.on_context_menu)
        view.connect('show-notification', self.on_notification)
        if related is None:
            view.connect('notify::title', self.on_title)
        return view

    # Mouse side buttons: 8 = back, 9 = forward.
    def on_mouse_button(self, view, event):
        if event.button == 8 and view.can_go_back():
            view.go_back()
            return True
        if event.button == 9 and view.can_go_forward():
            view.go_forward()
            return True
        return event.button in (8, 9)

    # Keep every page of this account on its own service; everything else opens in the browser.
    def on_policy(self, view, decision, kind):
        if kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            # Only clicked links leave the app; redirects and embedded frames (logins,
            # captchas) stay inside this account's walled-off sandbox.
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri()
            clicked = action.get_navigation_type() == WebKit2.NavigationType.LINK_CLICKED
            if clicked and not stays_inside(uri, self.service['app_hosts']):
                decision.ignore()
                open_external(uri)
                return True
        elif kind == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            if not stays_inside(uri, self.service['app_hosts']):
                decision.ignore()
                open_external(uri)
                return True
        elif kind == WebKit2.PolicyDecisionType.RESPONSE:
            headers = decision.get_response().get_http_headers()
            disposition = (headers.get_one('Content-Disposition') if headers else None) or ''
            if (disposition.strip().lower().startswith('attachment')
                    or not decision.is_mime_type_supported()):
                decision.download()
                return True
        return False

    def on_create(self, view, action):
        uri = action.get_request().get_uri()
        if uri and uri != 'about:blank' and not stays_inside(uri, self.service['app_hosts']):
            open_external(uri)
            return None
        # Same-service links that ask for a new window (sign-in, account chooser) open in
        # this account's own view; only script popups with no address get a window.
        if uri and uri != 'about:blank':
            view.load_uri(uri)
            return None
        popup = self.make_view(related=view)
        win = Gtk.Window(title=self.info['label'], default_width=1000, default_height=760)
        win.set_icon_from_file(str(ICON))
        win.add(popup)
        popup.connect('ready-to-show', lambda *_: win.show_all())
        popup.connect('close', lambda *_: win.destroy())
        return popup

    # Right-click: open this email (or the link under the pointer) in the browser, or copy it.
    def on_context_menu(self, view, menu, _event, hit):
        link = hit.get_link_uri() if hit.context_is_link() else None
        uri = link or view.get_uri()
        if not uri or not uri.startswith('https://'):
            return False
        what = 'link' if link else 'email'

        def item(label, fn):
            act = Gio.SimpleAction.new(f'raven-{len(menu.get_items())}', None)
            act.connect('activate', lambda *_: fn())
            return WebKit2.ContextMenuItem.new_from_gaction(act, label, None)

        def copy():
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(uri, -1)

        menu.append(WebKit2.ContextMenuItem.new_separator())
        menu.append(item(f'Open {what} in browser', lambda: open_external(uri)))
        menu.append(item(f'Copy {what} address', copy))
        return False

    def on_permission(self, view, request):
        if isinstance(request, WebKit2.NotificationPermissionRequest):
            request.allow()
        else:
            request.deny()  # camera, mic, location, etc.
        return True

    def on_notification(self, view, notification):
        self.last_web_note = time.monotonic()
        self.notify_newest(notification.get_title() or self.info['label'],
                           notification.get_body() or '')
        notification.connect('closed', lambda *_: None)
        return True

    # Toast for the newest unread email; clicking it opens that email.
    def notify_newest(self, fallback_title, fallback_body):
        def done(v, res):
            mail = None
            try:
                val = v.call_async_javascript_function_finish(res)
                if not val.is_null() and not val.is_undefined():
                    mail = json.loads(val.to_json(0))
            except (GLib.Error, ValueError):
                pass
            # The page title and the site's own notification can both fire for one email.
            key = (mail or {}).get('id') or (fallback_title, fallback_body)
            now = time.monotonic()
            seen = self.__dict__.setdefault('notified', {})
            for k in [k for k, t in seen.items() if now - t > 600]:
                del seen[k]
            if key in seen:
                return
            seen[key] = now
            if mail and mail.get('id'):
                code = find_code(mail.get('subject'), mail.get('snippet'))
                self.app.notify(self, mail['from'] or fallback_title,
                                mail['subject'] or fallback_body,
                                lambda: self.open_email(mail['id'], mail['url']), code=code)
            else:
                self.app.notify(self, fallback_title, fallback_body)
        self.view.call_async_javascript_function(NEWEST_JS, -1, None, None, None, None, done)

    def open_email(self, mail_id, url):
        self.app.show_window(self)
        self.show_mode('mail')
        self.app.sync_mode_buttons()
        args = GLib.Variant('a{sv}', {'id': GLib.Variant('s', mail_id),
                                      'url': GLib.Variant('s', url or '')})
        self.view.call_async_javascript_function(OPEN_JS, -1, args, None, None, None,
                                                 lambda v, res: None)

    def on_title(self, view, _pspec):
        n = unread_from_title(view.get_title())
        if n != self.unread:
            new = n - max(self.unread, 0)
            now = time.monotonic()
            # Unread went up after the page settled, and the site didn't already notify.
            if (new > 0 and now - getattr(self, 'load_time', now) > 30
                    and now - getattr(self, 'last_web_note', 0) > 15):
                self.notify_newest(f"{new} new email{'s' if new > 1 else ''}", f'{n} unread')
            self.unread = n
            self.refresh_label()
            self.app.update_badge()

    # Attachments go to quarantine, never execute, never auto-open.
    def on_download(self, _ctx, download):
        download.set_allow_overwrite(False)
        download.failed = False
        download.connect('decide-destination', self.on_destination)
        download.connect('failed', lambda d, _error: setattr(d, 'failed', True))
        download.connect('finished', self.on_download_done)

    def on_destination(self, download, suggested):
        private_dir(QUARANTINE)
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{safe_name(suggested)}"
        download.set_destination(GLib.filename_to_uri(free_path(str(QUARANTINE), name), None))
        return True

    def on_download_done(self, download):
        dest = download.get_destination()
        if download.failed or not dest:
            return
        path = Path(GLib.filename_from_uri(dest)[0])  # the address is %-encoded
        try:
            path.chmod(0o600)  # no execute bit
        except OSError:
            pass
        self.app.toaster.show('Attachment saved', path.name, self.info['label'],
                              lambda: self.app.open_quarantine(), ICON)


class Raven(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.window = None
        self.accounts = []
        self.last_ding = 0.0
        self.notes = []
        self.settings = load_settings()
        self.toaster = raven_toast.Toaster(self.settings.get('toast_monitor', ''))
        self.badge_dir = CACHE / 'badges-raven'
        self.services = SERVICES
        self.setup = None
        self.panel = None  # Raven's own tray panel, on desktops that allow one
        for key in ('bw', 'pass'):
            if self.settings.get(key + '_own'):
                self.own_login(key)
        bitwarden = providers.ALL['bw']
        bitwarden.ask_password = lambda done: raven_fill.master_password_dialog(self.window, done)
        try:
            bitwarden.lock_minutes = max(1.0, float(self.settings.get('bw_lock_minutes', 15)))
        except (TypeError, ValueError):
            pass

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Notify.init('Raven')
        for folder in (DATA, CACHE, CONFIG.parent):
            private_dir(folder)
        # WebKit can write a removed account's folders back before Raven closes.
        for account_id in self.settings.pop('removed', []):
            remove_account_files(account_id)
            save_settings(self.settings)
        settings = Gtk.Settings.get_default()
        settings.set_property('gtk-application-prefer-dark-theme', True)

        self.window = Gtk.ApplicationWindow(application=self, title='Raven',
                                            default_width=1280, default_height=860)
        self.window.set_icon_from_file(str(ICON))
        self.window.connect('delete-event', self.on_close)

        # Pages live in a tab-less notebook; switching happens from the compact title bar:
        # one button per service, each dropping down its accounts.
        self.notebook = Gtk.Notebook(show_tabs=False, show_border=False)
        self.current = None
        self.header = None
        self.notebook.connect('switch-page', self.on_switch)

        header = Gtk.HeaderBar(show_close_button=True)
        nav = Gtk.Box()
        nav.get_style_context().add_class('linked')
        self.nav_btns = []
        for icon, tip, forward in (('go-previous-symbolic', 'Back (mouse button 4)', False),
                                   ('go-next-symbolic', 'Forward (mouse button 5)', True)):
            b = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.MENU)
            b.set_tooltip_text(tip)
            b.set_sensitive(False)
            b.connect('clicked', lambda _b, f=forward: self.navigate(f))
            nav.pack_start(b, False, False, 0)
            self.nav_btns.append(b)
        header.pack_start(nav)
        self.service_btns = {}
        for key, svc in SERVICES.items():
            btn = Gtk.Button(label=svc['name'])
            btn.set_tooltip_text(f"{svc['name']} accounts")
            btn.connect('clicked', self.service_menu, key)
            header.pack_start(btn)
            self.service_btns[key] = btn
        # Mail | Calendar switch for the current account.
        modes = Gtk.Box()
        modes.get_style_context().add_class('linked')
        self.mode_btns = {}
        group = None
        for mode, text in (('mail', 'Mail'), ('calendar', 'Calendar')):
            b = Gtk.RadioButton.new_with_label_from_widget(group, text)
            b.set_mode(False)  # look like buttons, not radio dots
            group = group or b
            b.connect('toggled', self.on_mode_toggled, mode)
            modes.pack_start(b, False, False, 0)
            self.mode_btns[mode] = b
        header.pack_start(modes)
        self.syncing_mode = False
        add_btn = Gtk.Button.new_from_icon_name('list-add-symbolic', Gtk.IconSize.BUTTON)
        add_btn.set_tooltip_text('Add accounts')
        add_btn.connect('clicked', self.add_menu)
        more_btn = Gtk.Button.new_from_icon_name('view-more-symbolic', Gtk.IconSize.BUTTON)
        more_btn.set_tooltip_text('This account: rename, saved login, keep awake, remove')
        more_btn.connect('clicked', lambda b: self.current and self.account_menu(
            self.current, lambda m: m.popup_at_widget(
                b, raven_fill.Gdk_gravity('SOUTH_EAST'), raven_fill.Gdk_gravity('NORTH_EAST'),
                None)))

        def list_button(words, action):  # words and a small arrow: it opens a list
            button, box = Gtk.Button(), Gtk.Box(spacing=4)
            box.add(Gtk.Label(label=words))
            box.add(Gtk.Image.new_from_icon_name('pan-down-symbolic', Gtk.IconSize.MENU))
            button.add(box)
            button.connect('clicked', action)
            return button
        key_btn = list_button('Fill in', self.fill_menu)
        login_all_btn = list_button('Sign in to all', self.login_all_menu)
        self.login_all_btn = login_all_btn
        self.login_run = None
        header.pack_end(more_btn)
        header.pack_end(add_btn)
        header.pack_end(login_all_btn)
        header.pack_end(key_btn)
        self.window.set_titlebar(header)
        self.key_btn = key_btn
        self.name_password_manager()
        fill_action = Gio.SimpleAction.new('fill-login', None)
        fill_action.connect('activate', lambda *_: self.fill_login(self.key_btn))
        self.add_action(fill_action)
        self.set_accels_for_action('app.fill-login', ['<Control><Shift>l'])
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: self.quit() or False)
        quit_action = Gio.SimpleAction.new('quit', None)
        quit_action.connect('activate', lambda *_: self.quit())
        self.add_action(quit_action)
        self.set_accels_for_action('app.quit', ['<Control>q'])
        self.stack = Gtk.Stack()  # the mail pages, or the password manager page over them
        self.stack.add_named(self.notebook, 'mail')
        self.window.add(self.stack)
        self.header_tools = [nav, *self.service_btns.values(), modes, key_btn, login_all_btn,
                             add_btn, more_btn]

        for info in load_accounts():
            self.add_tab(Account(self, info))
        self.header = header
        self.refresh_header()

        if raven_tray.panel_supported():
            self.panel = raven_tray.TrayPanel(self, SERVICES, self.tray_actions())
            self.indicator = raven_tray.TrayIcon(str(ICON), self.panel.toggle, self.show_window)
        else:
            self.indicator = AI.Indicator.new('raven', str(ICON),
                                              AI.IndicatorCategory.COMMUNICATIONS)
            self.indicator.set_status(AI.IndicatorStatus.ACTIVE)
            self.indicator.set_title('Raven')
        self.build_tray_menu()
        self.window.show_all()
        if not (self.settings.get('setup_done') or self.settings.get('password_manager')
                or any(providers.saved_login(a.info) for a in self.accounts)):
            self.open_setup()

    def do_shutdown(self):
        if self.setup is not None:
            self.setup.leave()
        if self.window is not None:
            self.window.hide()
        for manager in providers.ALL.values():
            manager.shutdown()
        Gtk.Application.do_shutdown(self)

    def manager_name(self):
        manager = providers.default(self.settings)
        return manager.name if manager else 'a password manager'

    def name_password_manager(self):
        self.key_btn.set_tooltip_text('Fill in this sign-in from your password manager')
        self.login_all_btn.set_tooltip_text('Sign in to all your accounts')

    # --- the lists under the key and people buttons ---

    def manager_ready(self, choice, key):
        """Connected before, so it can be used at once. Otherwise its set-up page comes first."""
        if not providers.ALL[key].available():
            return False
        if key == 'bw' and self.settings.get('connected', {}).get('bw') != choice:
            return False
        return key in ('op', 'rbw') or key in self.settings.get('connected', {})

    def manager_list(self, anchor, heading, current, use, more=()):
        """A list of every password manager. use(manager) runs for one that is set up."""
        menu = Gtk.Menu()

        def add(words, action=None):
            item = Gtk.MenuItem(label=words, sensitive=action is not None)
            if action is not None:
                item.connect('activate', lambda *_: action())
            menu.append(item)
        add(heading)
        choices = [(c, k, title) for c, k, title, _about in raven_setup.CHOICES]
        if providers.ALL['rbw'].available():
            choices.append(('rbw', 'rbw', 'Bitwarden, using rbw'))
        for choice, key, title in choices:
            if self.manager_ready(choice, key):
                add(('✓ ' if key == current else '') + title,
                    lambda m=providers.ALL[key]: use(m))
            else:
                add(f'{title} (set up…)', lambda c=choice: self.open_setup(c))
        if more:
            menu.append(Gtk.SeparatorMenuItem())
            for words, action in more:
                add(words, action)
        menu.show_all()
        self.manager_menu = menu  # keep a reference while it is open
        menu.popup_at_widget(anchor, raven_fill.Gdk_gravity('SOUTH_EAST'),
                             raven_fill.Gdk_gravity('NORTH_EAST'), None)

    def current_manager(self, account=None):
        saved = account and providers.saved_login(account.info)
        manager = providers.default(self.settings)
        return saved[0] if saved else manager and manager.key

    def fill_menu(self, button):
        if self.current is None:
            return
        self.manager_list(
            button, 'Fill in this sign-in from:', self.current_manager(self.current),
            lambda m: self.fill_login(button, chosen=m),
            (('Use a different saved login…', lambda: self.fill_login(button, pick=True)),))

    def login_all_menu(self, button):
        if self.login_run is not None:
            self.login_all()  # stops it
            return
        self.manager_list(button, 'Sign in to all accounts from:', self.current_manager(),
                          self.login_all_from)

    def login_all_from(self, manager):
        """Use one manager for every account, find their logins in it by name, then sign in."""
        waiting = list(SERVICES)

        def next_service():
            if not waiting:
                self.persist()
                self.login_all()
                return
            key = waiting.pop(0)
            manager.list_logins(SERVICES[key]['hosts'],
                                lambda items, problem: listed(key, items, problem))

        def listed(key, items, problem):
            if problem:
                raven_fill._toast(f'{manager.name}: could not list logins', problem.text)
                if problem.kind == 'signed_out' and manager.key in ('bw', 'pass'):
                    self.open_setup(manager.key)
                return
            if len(waiting) == len(SERVICES) - 1:  # it answered, so switch to it
                self.use_manager(manager.key)
            providers.match_logins([a for a in self.accounts if a.info['service'] == key],
                                   manager, items)
            next_service()
        next_service()

    def set_password_manager(self, key):
        self.settings['password_manager'] = key
        save_settings(self.settings)
        self.name_password_manager()

    # --- the password manager page ---

    def open_setup(self, choice=None):
        if self.setup is None:
            self.setup = raven_setup.SetupPage(self)
            self.stack.add_named(self.setup, 'setup')
            self.setup.show_all()
            for tool in self.header_tools:
                tool.hide()
            self.header.set_title('Password manager')
            self.header.set_subtitle(None)
        self.stack.set_visible_child_name('setup')
        if choice:
            self.setup.open(choice)

    def close_setup(self):
        if self.setup is None:
            return
        self.setup.leave()
        page, self.setup = self.setup, None
        self.stack.set_visible_child_name('mail')
        page.destroy()
        self.settings['setup_done'] = True
        save_settings(self.settings)
        for tool in self.header_tools:
            tool.show()
        self.refresh_header()

    def own_login(self, key):
        """Give a manager's tool a sign-in folder of its own, apart from the one in a terminal."""
        folder = DATA / 'managers' / key
        private_dir(folder)
        manager = providers.ALL[key]
        manager.own_dir = str(folder)
        if self.window is None:  # starting up: only read what was saved
            if key == 'pass':
                manager.keyring = self.settings.get('pass_keyring', manager.keyring)
            return
        if key == 'pass':
            self.settings['pass_keyring'] = manager.keyring
        self.settings[key + '_own'] = True
        save_settings(self.settings)

    def use_manager(self, key, choice=None):
        """Fill every tab from this manager from now on."""
        if choice:
            self.settings.setdefault('connected', {})[key] = choice
        for account in self.accounts:
            providers.switch_login(account.info, key)
        self.persist()
        self.set_password_manager(key)

    def do_activate(self):
        # Autostart sets RAVEN_HIDDEN=1: the first launch stays in the tray (window built,
        # awake accounts running); later activations (app menu, tray) show the window.
        if os.environ.pop('RAVEN_HIDDEN', None) == '1':
            self.window.hide()
            return
        self.show_window()

    def add_tab(self, account):
        self.accounts.append(account)
        self.notebook.append_page(account.page, None)
        account.page.show()
        if self.header is not None:
            self.refresh_header()

    def refresh_header(self):
        for key, btn in self.service_btns.items():
            accs = [a for a in self.accounts if a.info['service'] == key]
            unread = sum(max(a.unread, 0) for a in accs)
            text = SERVICES[key]['name'] + (f'  {unread}' if unread else '')
            btn.set_label(text + '  ▾')
            ctx = btn.get_style_context()
            if self.current is not None and self.current.info['service'] == key:
                ctx.add_class('suggested-action')
            else:
                ctx.remove_class('suggested-action')
        if self.setup is not None:
            return
        if self.current is not None:
            self.header.set_title(self.current.info['label'])
            self.header.set_subtitle(SERVICES[self.current.info['service']]['name'])
        else:
            self.header.set_title('Raven')
            self.header.set_subtitle(None)

    # Click Proton / Gmail: its accounts drop down in a list. Press and drag an account up or
    # down to reorder; click to open it; right-click for its options. Dragging is done by hand
    # (press/motion/release) because GTK's drag-and-drop doesn't work inside popovers on Wayland.
    def service_menu(self, button, key):
        pop = Gtk.Popover(relative_to=button, position=Gtk.PositionType.BOTTOM)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, border_width=6)

        def options(row, event):
            pop.popdown()
            self.account_menu(row.account, lambda m: m.popup_at_pointer(event))
        box.pack_start(raven_tray.AccountList(
            self, key, lambda account: (pop.popdown(), self.show_window(account)), options),
            False, False, 0)
        add = Gtk.ModelButton(text=f"Add {SERVICES[key]['name']} account")
        add.connect('clicked', lambda *_: (pop.popdown(), self.add_account(key)))
        box.pack_start(Gtk.Separator(), False, False, 2)
        box.pack_start(add, False, False, 0)
        hint = Gtk.Label(label='Drag an account to reorder', xalign=0)
        hint.get_style_context().add_class('dim-label')
        box.pack_start(hint, False, False, 0)
        pop.add(box)
        pop.show_all()
        pop.popup()

    def tray_actions(self):
        return (('Sign in to all accounts', self.login_all), ('Reload all pages', self.reload_pages),
                ('Show a test notification', lambda: self.notify(None, 'Test from Raven',
                                                          'This is how new mail looks')),
                ('Open saved attachments', self.open_quarantine),
                ('Restart Raven', self.restart), ('Quit', self.quit))

    def build_tray_menu(self):
        if self.panel is not None:
            self.panel.refresh()
            return
        menu = Gtk.Menu()

        def add(where, words, action, usable=True):
            item = Gtk.MenuItem(label=words, sensitive=usable)
            item.connect('activate', lambda *_: action())
            where.append(item)
            return item
        show = add(menu, 'Open Raven', self.show_window)
        menu.append(Gtk.SeparatorMenuItem())
        for acc in self.accounts:
            same = [a for a in self.accounts if a.info['service'] == acc.info['service']]
            at = same.index(acc)
            sub = Gtk.Menu()
            add(sub, 'Open', lambda a=acc: self.show_window(a))
            if acc.awake:
                add(sub, '💤 Snooze', lambda a=acc: self.snooze(a))
            else:
                add(sub, 'Wake up', lambda a=acc: self.toggle_awake(a, True))
            add(sub, 'Move up', lambda a=acc, n=at: self.move_account(a, n - 1), at > 0)
            add(sub, 'Move down', lambda a=acc, n=at: self.move_account(a, n + 1),
                at < len(same) - 1)
            item = Gtk.MenuItem(label=raven_tray.account_text(acc))
            item.set_submenu(sub)
            menu.append(item)
        menu.append(Gtk.SeparatorMenuItem())
        mute = Gtk.CheckMenuItem(label='Mute sound')
        mute.set_active(bool(self.settings.get('muted')))
        mute.connect('toggled', lambda i: self.set_muted(i.get_active()))
        menu.append(mute)
        for words, action in self.tray_actions():
            add(menu, words, action)
        menu.show_all()
        self.indicator.set_menu(menu)
        self.indicator.set_secondary_activate_target(show)

    def set_muted(self, muted):
        self.settings['muted'] = muted
        save_settings(self.settings)
        self.update_badge()

    def reload_pages(self):
        for a in self.accounts:
            for v in (a.view, a.cal_view):
                if v is not None:
                    v.reload()

    def restart(self):
        # Replace this process with a fresh copy; logins live on disk, so nothing is lost.
        for manager in providers.ALL.values():
            manager.shutdown()
        env = dict(os.environ)
        if not self.window.is_visible():
            env['RAVEN_HIDDEN'] = '1'
        os.execve(sys.executable, [sys.executable, os.path.abspath(__file__)], env)

    def open_quarantine(self):
        private_dir(QUARANTINE)
        Gio.AppInfo.launch_default_for_uri(QUARANTINE.as_uri(), None)

    def show_window(self, account=None):
        if account is not None:
            self.close_setup()
            self.notebook.set_current_page(self.notebook.page_num(account.page))
        if self.current is not None:
            self.current.wake()  # it may have been snoozed while the window was hidden
            self.sync_mode_buttons()
        self.window.show()
        self.window.present()

    def on_switch(self, _nb, widget, _num):
        account = next((a for a in self.accounts if a.page is widget), None)
        if self.current is not None and self.current is not account:
            self.current.schedule_sleep()
        self.current = account
        if account is not None:
            account.wake()
        if self.header is not None:
            self.refresh_header()
            self.sync_mode_buttons()

    def on_mode_toggled(self, button, mode):
        if button.get_active() and not self.syncing_mode and self.current is not None:
            self.current.show_mode(mode)

    def navigate(self, forward):
        view = self.current and self.current.shown_view
        if view:
            view.go_forward() if forward else view.go_back()

    def sync_nav(self):
        view = self.current and self.current.shown_view
        back, forward = self.nav_btns
        back.set_sensitive(bool(view) and view.can_go_back())
        forward.set_sensitive(bool(view) and view.can_go_forward())

    def sync_mode_buttons(self):
        if self.current is None:
            return
        self.syncing_mode = True
        self.mode_btns[self.current.mode].set_active(True)
        self.syncing_mode = False
        self.sync_nav()

    def toggle_awake(self, account, awake):
        account.info['awake'] = awake
        account.refresh_label()
        if awake:
            account.wake()
        elif account is not self.current:
            account.schedule_sleep()
        self.persist()

    def snooze(self, account):
        """Put an account to sleep now. One being read sleeps after it is left."""
        account.info['awake'] = False
        account.refresh_label()
        if account is not self.current or not self.window.is_visible():
            if account.sleep_timer:
                GLib.source_remove(account.sleep_timer)
            account.sleep()
        self.persist()

    def on_close(self, *_):
        self.window.hide()  # close to tray
        if self.current is not None:
            self.current.schedule_sleep()  # only if it is a sleeping account
        return True

    # Per-account options (from ⋯ or right-clicking an account in a service menu).
    def account_menu(self, account, popup):
        menu = Gtk.Menu()
        rename = Gtk.MenuItem(label='Rename…')
        rename.connect('activate', lambda *_: self.rename_dialog(account))
        several = len(providers.installed()) > 1
        pick = Gtk.MenuItem(label='Choose saved login…' if several
                            else f'Choose {self.manager_name()} login…')
        pick.connect('activate', lambda *_: (self.show_window(account),
                                             self.fill_login(self.key_btn, pick=True)))
        menu.append(pick)
        current = providers.default(self.settings)
        managers = Gtk.MenuItem(label=f"Password manager: {current.name if current else 'none'}…")
        managers.connect('activate', lambda *_: self.open_setup())
        menu.append(managers)
        same = [a for a in self.accounts if a.info['service'] == account.info['service']]
        pos = same.index(account)
        for text, target in (('⇈ Move to top', 0), ('↑ Move up', pos - 1),
                             ('↓ Move down', pos + 1)):
            mi = Gtk.MenuItem(label=text)
            mi.set_sensitive(0 <= target < len(same) and target != pos)
            mi.connect('activate', lambda _m, t=target: self.move_account(account, t))
            menu.append(mi)
        awake = Gtk.CheckMenuItem(label='Keep awake (notifications + badge)')
        awake.set_active(account.awake)
        awake.connect('toggled', lambda item: self.toggle_awake(account, item.get_active()))
        menu.append(awake)
        remove = Gtk.MenuItem(label='Remove account…')
        remove.connect('activate', lambda *_: self.remove_dialog(account))
        menu.append(rename)
        menu.append(remove)
        menu.append(Gtk.SeparatorMenuItem())
        quit_item = Gtk.MenuItem(label='Quit Raven')  # some desktops show no tray icon
        quit_item.connect('activate', lambda *_: self.quit())
        menu.append(quit_item)
        menu.show_all()
        self._account_menu = menu  # keep a reference while it's open
        popup(menu)

    def ask(self, title, label_text, initial='', with_service=False):
        dlg = Gtk.Dialog(title=title, transient_for=self.window, modal=True)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'OK', Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        combo = None
        if with_service:
            combo = Gtk.ComboBoxText()
            for key, svc in SERVICES.items():
                combo.append(key, svc['name'])
            combo.set_active(0)
            box.add(combo)
        box.add(Gtk.Label(label=label_text, xalign=0))
        entry = Gtk.Entry(text=initial, activates_default=True)
        box.add(entry)
        dlg.show_all()
        resp = dlg.run()
        result = (entry.get_text().strip(), combo.get_active_id() if combo else None)
        dlg.destroy()
        return result if resp == Gtk.ResponseType.OK else (None, None)

    def new_id(self, service):
        # Never reused, so a new account cannot pick up a removed account's files.
        return f'{service}-{uuid.uuid4().hex[:8]}'

    def add_menu(self, button):
        menu = Gtk.Menu()
        for key, svc in SERVICES.items():
            mi = Gtk.MenuItem(label=f"Add {svc['name']} account")
            mi.connect('activate', lambda _m, k=key: self.add_account(k))
            menu.append(mi)
        menu.append(Gtk.SeparatorMenuItem())
        for manager in providers.installed():
            imp = Gtk.MenuItem(label=f'Add every account saved in {manager.name}…')
            imp.connect('activate', lambda _i, m=manager: self.import_accounts(m))
            menu.append(imp)
        if not providers.installed():
            imp = Gtk.MenuItem(label='Add every account saved in a password manager…')
            imp.connect('activate', lambda *_: raven_fill._toast(
                'Raven: no password manager', providers.none_installed_text()))
            menu.append(imp)
        menu.show_all()
        menu.popup_at_widget(button, raven_fill.Gdk_gravity('SOUTH_EAST'),
                             raven_fill.Gdk_gravity('NORTH_EAST'), None)

    def add_account(self, service, label=None, login=None, show=True, awake=True):
        info = {'id': self.new_id(service), 'service': service,
                'label': label or SERVICES[service]['name'], 'awake': awake}
        if login:
            providers.remember_login(info, *login)
        acc = Account(self, info)
        self.add_tab(acc)
        self.persist()
        if show:
            self.show_window(acc)
        return acc

    def relabel(self, account, label):
        account.info['label'] = label
        account.unread = -1
        account.refresh_label()
        self.build_tray_menu()

    # One tab per saved login for Proton/Gmail that doesn't have a tab yet.
    def import_accounts(self, manager):
        pending = list(SERVICES)
        found = []

        def next_service():
            if not pending:
                return confirm()
            key = pending.pop(0)
            manager.list_logins(SERVICES[key]['hosts'],
                                lambda items, problem, k=key: got(k, items, problem))

        def got(key, items, problem):
            if problem:
                raven_fill._toast(f'{manager.name}: could not list logins', problem.text)
                return
            used = {providers.saved_login(a.info) for a in self.accounts}
            names = {providers.same_login_key(a.info['label']) for a in self.accounts
                     if a.info['service'] == key}
            for i in providers.newest_per_name(items):
                k = providers.same_login_key(i['name'])
                if (manager.key, i['id']) not in used and k not in names:
                    names.add(k)
                    found.append((key, i))
            next_service()

        def confirm():
            if not found:
                raven_fill._toast(f'Raven: every {manager.name} login already has a tab')
                return
            counts = {}
            for key, _ in found:
                counts[SERVICES[key]['name']] = counts.get(SERVICES[key]['name'], 0) + 1
            summary = ', '.join(f'{n} {s}' for s, n in counts.items())
            dlg = Gtk.MessageDialog(transient_for=self.window, modal=True,
                                    message_type=Gtk.MessageType.QUESTION,
                                    buttons=Gtk.ButtonsType.YES_NO,
                                    text=f'Add {len(found)} accounts?')
            dlg.format_secondary_text(f'{summary}. Each gets its own walled-off tab, '
                                      'named after its login. They start asleep (💤): '
                                      'right-click a tab → Keep awake for notifications.')
            resp = dlg.run()
            dlg.destroy()
            if resp != Gtk.ResponseType.YES:
                return
            for key, item in found:
                self.add_account(key, item['name'], (manager.key, item['id']), show=False,
                                 awake=False)

        next_service()

    def rename_dialog(self, account):
        label, _ = self.ask('Rename account', 'Tab name:', account.info['label'])
        if label:
            self.relabel(account, label)
            self.persist()

    def remove_dialog(self, account):
        dlg = Gtk.MessageDialog(transient_for=self.window, modal=True,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.YES_NO,
                                text=f"Remove {account.info['label']}?")
        dlg.format_secondary_text('Its tab and saved login are deleted from this computer. '
                                  'Restart Raven to wipe the last of its files.')
        resp = dlg.run()
        dlg.destroy()
        if resp != Gtk.ResponseType.YES:
            return
        if account.sleep_timer:
            GLib.source_remove(account.sleep_timer)
            account.sleep_timer = 0
        if self.current is account:
            self.current = None
        self.notebook.remove_page(self.notebook.page_num(account.page))
        self.accounts.remove(account)
        account.page.destroy()
        self.delete_data(account)
        self.persist()
        self.update_badge()

    def delete_data(self, account):
        """Wipe through WebKit first, so it does not write the files back afterwards."""
        self.settings.setdefault('removed', []).append(account.info['id'])
        save_settings(self.settings)

        def done(manager, res):
            try:
                manager.clear_finish(res)
            except GLib.Error:
                pass
            remove_account_files(account.info['id'])
        account.context.get_website_data_manager().clear(
            WebKit2.WebsiteDataTypes.ALL, 0, None, done)

    def fill_login(self, anchor, pick=False, chosen=None):
        if self.setup is not None:
            return
        page = self.notebook.get_current_page()
        widget = self.notebook.get_nth_page(page)
        account = next((a for a in self.accounts if a.page is widget), None)
        if account is not None:
            raven_fill.fill(self, account, anchor, pick=pick, chosen=chosen)

    def login_all(self):
        if self.login_run is not None:
            self.login_run.cancel()  # second click stops it
            return
        if not providers.installed():
            self.open_setup()
            return
        self.login_run = raven_loginall.LoginAll(self, DATA / 'accounts')
        self.login_all_btn.set_tooltip_text('Signing in… click to stop')
        self.login_run.start()

    def login_all_status(self, text):
        if text:
            self.header.set_subtitle(text)
        else:
            self.refresh_header()

    def login_all_done(self, _run):
        self.login_run = None
        self.name_password_manager()

    # Reorder within its service's list; the order is saved and used everywhere.
    def move_account(self, account, target):
        same = [a for a in self.accounts if a.info['service'] == account.info['service']]
        same.remove(account)
        same.insert(target, account)
        it = iter(same)
        self.accounts = [next(it) if a.info['service'] == account.info['service'] else a
                         for a in self.accounts]
        self.persist()

    def persist(self):
        save_accounts([a.info for a in self.accounts])
        self.build_tray_menu()
        if self.header is not None:
            self.refresh_header()

    def notify(self, account, title, body, on_click=None, code=None):
        if on_click is None:
            on_click = (lambda: self.show_window(account)) if account else self.show_window
        self.toaster.show(title, body, account.info['label'] if account else None,
                          on_click, ICON, code=code)
        now = time.monotonic()
        player = shutil.which('pw-play') or shutil.which('paplay')
        if player and not self.settings.get('muted') and now - self.last_ding > 2:
            self.last_ding = now
            subprocess.Popen([player, str(DING)], stdout=subprocess.DEVNULL)

    def update_badge(self):
        total = sum(max(a.unread, 0) for a in self.accounts)
        muted = ' (sound muted)' if self.settings.get('muted') else ''
        self.indicator.set_title((f'Raven: {total} unread' if total else 'Raven') + muted)
        if not total:
            self.indicator.set_icon_full(str(ICON), 'Raven')
            return
        text = '99+' if total > 99 else str(total)
        out = self.badge_dir / f"{text.replace('+', 'plus')}.png"
        magick = shutil.which('magick') or shutil.which('convert')  # ImageMagick 7 or 6
        if magick and not out.exists():
            self.badge_dir.mkdir(parents=True, exist_ok=True)
            size = {1: 24, 2: 19}.get(len(text), 14)
            subprocess.run([magick, str(ICON), '-resize', '64x64', '(', '-size', '40x40',
                            'xc:none', '-fill', '#e5484d', '-draw', 'circle 20,20 20,1',
                            '-fill', 'white', '-font', 'DejaVu-Sans-Bold', '-pointsize',
                            str(size), '-gravity', 'center', '-annotate', '+0+1', text, ')',
                            '-gravity', 'northeast', '-composite', str(out)], check=False)
        self.indicator.set_icon_full(str(out if out.exists() else ICON), f'{total} unread')


if __name__ == '__main__':
    Raven().run(None)