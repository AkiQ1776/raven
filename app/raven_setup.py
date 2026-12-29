# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""The first page: pick a password manager and connect it.

Shown once on a new install, and again from ⋮ → Password manager. It replaces the mail pages in the
window while it is open. Passwords are never typed here: Bitwarden asks in a terminal window,
Proton Pass in the browser, and 1Password in its own app.
"""
import tempfile
from pathlib import Path

from gi.repository import Gio, GLib, Gtk

import raven_providers as P

# (id, provider, title, what it says underneath)
CHOICES = (
    ('op', 'op', '1Password', 'Uses the 1Password app on this computer'),
    ('pass', 'pass', 'Proton Pass', 'Paid Proton Pass plans only. Sign in once in your browser'),
    ('bw', 'bw', 'Bitwarden', 'A normal account at bitwarden.com or bitwarden.eu'),
    ('bw_own', 'bw', 'Bitwarden on my own server',
     'Self-hosted Bitwarden or Vaultwarden, at your own web address'),
)
CLOUD = (('https://vault.bitwarden.com', 'bitwarden.com (most accounts)'),
         ('https://vault.bitwarden.eu', 'bitwarden.eu (accounts made in the EU)'))


class SetupPage(Gtk.ScrolledWindow):
    def __init__(self, app):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.app = app
        self.run = 0          # raised on every page change, so late answers are dropped
        self.stop = None      # cancels a sign-in that is under way
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=32,
                           halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.box.set_size_request(480, -1)
        self.add(self.box)
        self.start()

    # --- building blocks ----------------------------------------------------------------

    def page(self, title, *lines):
        self.leave()
        for child in self.box.get_children():
            child.destroy()
        heading = self.text(title)
        heading.get_style_context().add_class('title-1')
        heading.set_markup(f'<span size="x-large" weight="bold">{GLib.markup_escape_text(title)}'
                           '</span>')
        for line in lines:
            self.text(line)
        return self.run

    def leave(self):
        """Forget anything still running for the page that was shown."""
        self.run += 1
        if self.stop is not None:
            stop, self.stop = self.stop, None
            stop()

    def text(self, words):
        label = Gtk.Label(label=words, xalign=0, wrap=True, max_width_chars=56, width_chars=40)
        self.box.pack_start(label, False, False, 0)
        label.show()
        return label

    def buttons(self, *pairs):
        """The first one is the main action."""
        row = Gtk.Box(spacing=8, margin_top=8)
        for n, (words, action) in enumerate(pairs):
            button = Gtk.Button(label=words)
            button.connect('clicked', lambda _b, a=action: a())
            row.pack_start(button, False, False, 0)
            if n == 0:
                button.get_style_context().add_class('suggested-action')
                first = button
        self.box.pack_start(row, False, False, 0)
        row.show_all()
        first.grab_focus()
        return first

    def busy(self, words, detail=''):
        run = self.page(words, *([detail] if detail else []))
        spinner = Gtk.Spinner(active=True, halign=Gtk.Align.START)
        spinner.set_size_request(24, 24)
        self.box.pack_start(spinner, False, False, 0)
        spinner.show()
        self.buttons(('Cancel', self.start))
        return run

    # --- the first page -----------------------------------------------------------------

    def start(self):
        self.page('Where do you keep your passwords?',
                  'Raven can fill in your Proton and Gmail sign-ins from it.')
        current = self.app.settings.get('password_manager')
        for choice, key, title, about in CHOICES:
            own = self.app.settings.get('bw_server') not in (None, *(s for s, _ in CLOUD))
            used = key == current and (key != 'bw' or own == (choice == 'bw_own'))
            self.choice(title, about, P.ALL[key], used,
                        lambda c=choice: self.open(c))
        if P.ALL['rbw'].available():
            self.choice('Bitwarden, using rbw', 'The rbw tool you already have', P.ALL['rbw'],
                        current == 'rbw', lambda: self.connect_to(P.ALL['rbw']))
        done = bool(current or self.app.settings.get('setup_done'))
        later = Gtk.Button(label='Back to my mail' if done else "Skip, I'll type them myself",
                           relief=Gtk.ReliefStyle.NONE, halign=Gtk.Align.START, margin_top=4)
        later.connect('clicked', lambda *_: self.app.close_setup())
        self.box.pack_start(later, False, False, 0)
        later.show()

    def choice(self, title, about, manager, current, action):
        row = Gtk.Box(spacing=16, margin=8)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        name = Gtk.Label(xalign=0)
        name.set_markup(f'<b>{GLib.markup_escape_text(title)}</b>')
        words.add(name)
        words.add(Gtk.Label(label=about, xalign=0))
        row.pack_start(words, True, True, 0)
        note = 'In use' if current else '' if manager.available() else 'Needs a small tool'
        if note:
            row.pack_end(Gtk.Label(label=note), False, False, 0)
        button = Gtk.Button()
        button.add(row)
        button.connect('clicked', lambda *_: action())
        self.box.pack_start(button, False, False, 0)
        button.show_all()

    def open(self, choice):
        """Go straight to one choice: 'op', 'pass', 'bw' or 'bw_own'."""
        manager = P.ALL['bw' if choice == 'bw_own' else choice]
        if not manager.available():
            self.missing(choice, manager)
        elif choice in ('bw', 'bw_own'):
            self.bitwarden(choice)
        else:
            self.connect_to(manager)

    def missing(self, choice, manager):
        self.page(f'{manager.name} needs one more tool',
                  f'The {manager.name} app is not enough. Raven also needs its command-line '
                  f'tool, {manager.command}.',
                  'Install it from its web page, then come back and check again.')
        self.buttons(('Open the web page',
                      lambda: Gio.AppInfo.launch_default_for_uri(manager.get_it, None)),
                     ('Check again', lambda: self.open(choice)), ('Back', self.start))

    # --- connecting ---------------------------------------------------------------------

    def connect_to(self, manager):
        """Read the list of logins once: that proves the manager answers and is unlocked."""
        run = self.busy(f'Connecting to {manager.name}…',
                        'If it asks you to unlock, approve it.')

        def listed(items, problem):
            if run != self.run:
                return
            if problem and problem.kind == 'signed_out' and manager.key == 'pass':
                self.proton()
            elif problem:
                self.trouble(problem.text, lambda: self.connect_to(manager))
            else:
                self.connected(manager, len(P.newest_per_name(items)))
        hosts = [h for s in self.app.services.values() for h in s['hosts']]
        manager.list_logins(hosts, listed)

    def trouble(self, why, again):
        self.page('That did not work', why)
        self.buttons(('Try again', again), ('Back', self.start))

    def connected(self, manager, count):
        self.app.use_manager(manager.key)
        found = ('It has no saved Proton or Google logins yet. Add one there, with its web '
                 'address, and Raven will find it.' if not count else
                 f"Raven found {count} Proton or Google login{'' if count == 1 else 's'}.")
        self.page(f'{manager.name} is connected', found,
                  'On a sign-in page, press the key button at the top to fill it in.')
        self.buttons(('Go to my mail', self.app.close_setup), ('Choose another', self.start))

    # --- Bitwarden ----------------------------------------------------------------------

    def bitwarden(self, choice):
        bw = P.ALL['bw']
        run = self.busy('Checking Bitwarden…')

        def checked(account, problem):
            if run != self.run:
                return
            if problem:
                self.trouble(problem.text, lambda: self.bitwarden(choice))
            elif account['signed_in']:
                self.page('You are signed in to Bitwarden',
                          f"{account['email'] or 'This account'} at {account['server']}")
                self.buttons(('Use this account', lambda: self.connect_to(bw)),
                             ('Sign in to another', lambda: self.bitwarden_server(choice)),
                             ('Back', self.start))
            else:
                self.bitwarden_server(choice)
        bw.account(checked)

    def bitwarden_server(self, choice, typed='', wrong=''):
        if choice == 'bw_own':
            self.page('Your Bitwarden server', 'Type the address you open in your browser to '
                      'reach your vault. It has to start with https.')
            entry = Gtk.Entry(text=typed, placeholder_text='https://vault.example.com',
                              input_purpose=Gtk.InputPurpose.URL, activates_default=False)
            entry.get_accessible().set_name('Server address')
            self.box.pack_start(entry, False, False, 0)
            entry.show()

            def go(*_):
                server = P.clean_server(entry.get_text())
                if server is None:
                    self.bitwarden_server(choice, entry.get_text(),
                                          'That is not a full https address.')
                else:
                    self.bitwarden_sign_in(choice, server)
            entry.connect('activate', go)
        else:
            self.page('Which Bitwarden do you use?')
            picks, group = [], None
            for server, words in CLOUD:
                pick = Gtk.RadioButton.new_with_label_from_widget(group, words)
                group = group or pick
                self.box.pack_start(pick, False, False, 0)
                pick.show()
                picks.append((pick, server))

            def go(*_):
                self.bitwarden_sign_in(choice, next(s for p, s in picks if p.get_active()))
        if wrong:
            self.text(wrong)
        self.text('A terminal window opens next and asks for your email, master password and '
                  '2FA code. Nothing shows while you type the password: that is normal.')
        self.buttons(('Sign in', go), ('Back', self.start))
        if choice == 'bw_own':
            entry.grab_focus()

    def bitwarden_sign_in(self, choice, server):
        bw = P.ALL['bw']
        run = self.busy('Reaching the server…', server)

        def ready(_value, problem):
            if run != self.run:
                return
            if problem:
                self.bitwarden_server(choice, server, problem.text)
                return
            self.in_terminal(bw, lambda: self.bitwarden_sign_in(choice, server))
        self.app.settings['bw_server'] = server  # saved with the line below
        self.app.own_login('bw')
        bw.use_server(server, ready)

    # --- Proton Pass --------------------------------------------------------------------

    def proton(self):
        self.page('Sign in to Proton Pass',
                  'This needs a paid Proton Pass plan: Proton does not allow it on Proton Free.',
                  'Your browser opens on Proton\'s sign-in page. Sign in there, then come back '
                  'here. Raven never sees that password.')
        self.buttons(('Open my browser', self.proton_sign_in), ('Back', self.start))

    def proton_sign_in(self):
        manager = P.ALL['pass']
        self.app.own_login('pass')
        run = self.busy('Waiting for your browser…', 'Finish signing in there. This page moves '
                        'on by itself.')

        def finished(problem):
            if run != self.run:
                return
            self.stop = None
            self.app.own_login('pass')  # keeps which keyring worked
            if problem is None:
                self.connect_to(manager)
            elif problem.kind == 'plan':
                self.page('Your Proton plan does not include this', 'You signed in fine, but '
                          'Proton only lets other apps like Raven read Proton Pass on a paid '
                          'plan, such as Pass Plus. Proton signed Raven out again.',
                          'You can still copy a password from the Proton Pass app and paste it '
                          'into the sign-in page, or pick another password manager.')
                self.buttons(('Choose another', self.start),
                             ('Try another Proton account', self.proton_sign_in))
            elif problem.kind == 'extra_password':
                self.page('Your Proton Pass has an extra password', 'Raven opens a terminal '
                          'window for this one. Open the link it shows, sign in, then type the '
                          'extra password there.')
                self.buttons(('Continue', lambda: self.in_terminal(manager, self.proton)),
                             ('Back', self.start))
            else:
                self.trouble(problem.text, self.proton_sign_in)
        self.stop = manager.web_login(
            lambda url: Gio.AppInfo.launch_default_for_uri(url, None), finished)

    # --- sign-in in a terminal ----------------------------------------------------------

    def in_terminal(self, manager, again):
        run = self.busy('Waiting for the terminal window…',
                        f'Sign in to {manager.name} there. This page moves on by itself.')
        folder = tempfile.TemporaryDirectory(prefix='raven-')
        result = Path(folder.name) / 'result'
        if not P.open_terminal(manager.terminal_login(str(result))):
            self.trouble('Raven found no terminal app to open. Install one, for example Konsole '
                         'or GNOME Terminal.', again)
            return

        def look():
            if run != self.run:
                folder.cleanup()
                return False
            if not result.exists() or not result.read_text().strip():
                return True
            worked = result.read_text().strip() == '0'
            folder.cleanup()
            if worked:
                self.connect_to(manager)
            else:
                self.trouble(f'The {manager.name} sign-in did not finish.', again)
            return False
        GLib.timeout_add(500, look)
