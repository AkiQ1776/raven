# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Password managers Raven can fill sign-ins from: 1Password, Bitwarden and Proton Pass.

One class per command-line tool, all with the same methods: available, list_logins, get_login
and get_code. Every call runs without blocking and has a time limit. No password, session key or
code ever goes into command arguments, and tool output is never shown or logged.
"""
import json
import os
import re
import shutil
import subprocess
from urllib.parse import urlparse

from gi.repository import Gio, GLib

# Where per-user installs put these tools; a desktop session's PATH often leaves them out.
USER_BINS = ('~/.local/bin', '~/.cargo/bin')
SAFE_ID = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_=-]*')


class Problem(Exception):
    """Why a tool call failed. The text is written by Raven, never copied from the tool."""

    def __init__(self, kind, text):
        super().__init__(text)
        self.kind = kind
        self.text = text


def find_tool(command):
    path = shutil.which(command)
    if path:
        return path
    extra = os.pathsep.join(os.path.expanduser(d) for d in USER_BINS)
    return shutil.which(command, path=extra)


def host_matches(url, hosts):
    """True if this saved web address is on one of the hosts or a subdomain of one."""
    if not isinstance(url, str) or not url:
        return False
    try:
        u = urlparse(url if '://' in url else 'https://' + url)
        host = (u.hostname or '').rstrip('.')
    except ValueError:
        return False
    if u.scheme not in ('http', 'https'):
        return False
    return any(host == h or host.endswith('.' + h) for h in hosts)


def clean_server(address):
    """A typed server address as 'https://host[:port][/path]', or None if it is not one."""
    address = address.strip()
    if '://' not in address:
        address = 'https://' + address
    try:
        u = urlparse(address)
        host, port = u.hostname or '', u.port
    except ValueError:
        return None
    if (u.scheme != 'https' or u.username is not None or u.password is not None or u.query
            or u.fragment or not re.fullmatch(r'[a-z0-9]([a-z0-9.-]*[a-z0-9])?', host)
            or not re.fullmatch(r'[A-Za-z0-9._~/-]*', u.path)):
        return None
    return f"https://{host}{f':{port}' if port else ''}{u.path.rstrip('/')}"


# Runs in the terminal window. $1 result file, $2 name, then NAME=value..., the tool and its
# arguments. The tool's normal output is dropped only for bw, which prints its session key there.
TERMINAL_SCRIPT = r'''
result=$1 name=$2; shift 2
echo "Sign in to $name for Raven"; echo
if [ "$name" = Bitwarden ]; then env "$@" >/dev/null; else env "$@"; fi
status=$?
echo "$status" > "$result"
if [ "$status" != 0 ]; then echo; echo "Sign-in did not finish. Press Enter to close."; read -r _; fi
'''
# How each terminal takes a command to run.
TERMINALS = (('konsole', '-e'), ('ptyxis', '--'), ('kgx', '--'), ('gnome-terminal', '--'),
             ('xfce4-terminal', '-x'), ('mate-terminal', '-x'), ('kitty', None), ('foot', None),
             ('alacritty', '-e'), ('xterm', '-e'), ('x-terminal-emulator', '-e'))


def open_terminal(argv):
    """Run argv in a new terminal window. False if there is no terminal."""
    for name, flag in TERMINALS:
        path = shutil.which(name)
        if path:
            try:
                Gio.Subprocess.new([path, *([flag] if flag else []), *argv],
                                   Gio.SubprocessFlags.NONE)
                return True
            except GLib.Error:
                continue
    return False


def run_process(argv, env, timeout, done):
    """Run a command without blocking; done(exit_status or None on timeout, stdout, stderr)."""
    launcher = Gio.SubprocessLauncher.new(
        Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE
        | Gio.SubprocessFlags.STDERR_PIPE)
    launcher.set_environ([f'{k}={v}' for k, v in env.items()])
    try:
        proc = launcher.spawnv(argv)
    except GLib.Error:
        done(127, '', '')
        return
    cancel = Gio.Cancellable()
    state = {'timer': 0, 'late': False}

    def too_late():
        state['timer'] = 0
        state['late'] = True
        proc.force_exit()
        cancel.cancel()  # a background helper may still hold the pipes open
        return False

    def finish(p, res):
        if state['timer']:
            GLib.source_remove(state['timer'])
        try:
            _ok, out, err = p.communicate_utf8_finish(res)
        except (GLib.Error, UnicodeError):
            done(None if state['late'] else 1, '', '')
            return
        if state['late']:
            done(None, '', '')
            return
        status = p.get_exit_status() if p.get_if_exited() else 1
        done(status, out or '', err or '')

    state['timer'] = GLib.timeout_add_seconds(timeout, too_late)
    proc.communicate_utf8_async(None, cancel, finish)  # None closes stdin at once


class Provider:
    key = ''      # saved with each tab
    name = ''     # shown to the user
    command = ''
    get_it = ''   # where to get the tool
    timeout = 90  # seconds, long enough to answer an unlock prompt
    own_dir = None  # the tool's sign-in folder, when it was signed in from Raven

    def available(self):
        return find_tool(self.command) is not None

    # --- the common methods -------------------------------------------------------------

    def list_logins(self, hosts, done):
        """done(items, problem). Each item: {'id', 'name', 'updated'}, matched by web address."""
        raise NotImplementedError

    def get_login(self, item_id, done):
        """done({'username', 'password'}, problem)."""
        raise NotImplementedError

    def get_code(self, item_id, done):
        """done(code, problem). problem.kind is 'no_code' when none is saved."""
        raise NotImplementedError

    def shutdown(self):
        pass

    # --- helpers ------------------------------------------------------------------------

    def environment(self):
        return dict(os.environ)

    def own_environment(self):
        """The variables that point the tool at Raven's own sign-in."""
        return {}

    def terminal_login(self, result):
        """Command line that signs in inside a terminal and writes the exit status to a file."""
        own = [f'{k}={v}' for k, v in self.own_environment().items()]
        return ['/bin/sh', '-c', TERMINAL_SCRIPT, 'raven', result, self.name, *own,
                find_tool(self.command) or self.command, 'login']

    def classify(self, err):
        """(kind, text) from the tool's error output."""
        low = err.lower()
        if 'cancel' in low or 'dismissed' in low:
            return 'cancelled', f'{self.name}: unlock was cancelled'
        if 'not signed in' in low or 'not currently signed in' in low or 'no accounts' in low:
            return 'signed_out', f'{self.name} is signed out. {self.sign_in_help}'
        if re.search(r'\blocked\b', low):
            return 'locked', f'{self.name} is locked. {self.unlock_help}'
        return 'failed', (f'{self.name} could not do that. Try `{self.command}` in a terminal '
                          'to see why.')

    sign_in_help = ''
    unlock_help = ''

    def call(self, args, parse, done, extra_env=None, timeout=None):
        """Run the tool and hand parse(stdout) to done(value, problem)."""
        path = find_tool(self.command)
        if path is None:
            done(None, Problem('missing', f'{self.name} is not installed. Get it: {self.get_it}'))
            return
        env = self.environment()
        env.update(extra_env or {})
        folder = os.path.dirname(path)  # helpers installed next to the tool (rbw-agent)
        if folder not in env.get('PATH', '').split(os.pathsep):
            env['PATH'] = env.get('PATH', '') + os.pathsep + folder

        def finished(status, out, err):
            if status is None:
                done(None, Problem('timeout', f'{self.name} did not answer in time'))
            elif status != 0:
                done(None, Problem(*self.classify(err)))
            else:
                try:
                    value = parse(out)
                except Problem as problem:
                    done(None, problem)
                except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                    # Not chained or printed: a parse error can quote the secret it choked on.
                    done(None, Problem('bad_output',
                                       f'{self.name} sent an answer Raven cannot read'))
                else:
                    done(value, None)

        run_process([path, *args], env, timeout or self.timeout, finished)

    def bad_id(self, item_id, done):
        """Refuse an id that could be read as an option."""
        if isinstance(item_id, str) and SAFE_ID.fullmatch(item_id):
            return False
        done(None, Problem('no_item', f'{self.name}: the saved login is not valid. Pick again.'))
        return True


def text(value):
    return value if isinstance(value, str) else ''


def code_from(out, provider):
    code = out.strip()
    if not code:
        raise Problem('no_code', f'{provider.name}: no 2FA code saved in this login')
    if not re.fullmatch(r'[A-Za-z0-9]{4,10}', code):
        raise ValueError
    return code


class OnePassword(Provider):
    key, name, command = 'op', '1Password', 'op'
    get_it = 'https://www.1password.dev/cli/get-started'
    timeout = 120
    sign_in_help = ('In the 1Password app, turn on Settings → Developer → Integrate with '
                    '1Password CLI.')
    unlock_help = 'Unlock the 1Password app and try again.'

    def list_logins(self, hosts, done):
        def parse(out):
            found = []
            for i in json.loads(out or '[]'):
                if any(host_matches(u.get('href'), hosts) for u in i.get('urls') or []):
                    found.append({'id': text(i['id']),
                                  'name': text(i.get('additional_information'))
                                  or text(i.get('title')),
                                  'user': text(i.get('additional_information')),
                                  'updated': text(i.get('updated_at'))})
            return found
        self.call(['item', 'list', '--categories', 'Login', '--format', 'json'], parse, done)

    def get_login(self, item_id, done):
        if self.bad_id(item_id, done):
            return

        def parse(out):
            data = json.loads(out)
            fields = {f.get('id') or f.get('label'): f.get('value')
                      for f in (data if isinstance(data, list) else [data])}
            return {'username': fields.get('username'), 'password': fields.get('password')}
        self.call(['item', 'get', item_id, '--fields', 'label=username,label=password',
                   '--reveal', '--format', 'json'], parse, done)

    def get_code(self, item_id, done):
        if self.bad_id(item_id, done):
            return

        def answered(code, problem):
            if problem and problem.kind == 'failed':
                problem = Problem('no_code', '1Password: no 2FA code saved in this login')
            done(code, problem)
        self.call(['item', 'get', item_id, '--otp'], lambda out: code_from(out, self), answered)


class Bitwarden(Provider):
    """The official `bw`. It needs a session key, which lives only in this object."""
    key, name, command = 'bw', 'Bitwarden', 'bw'
    get_it = 'https://bitwarden.com/help/cli/'
    timeout = 60
    sign_in_help = 'Open ⋮ → Password manager to sign in.'
    unlock_help = 'Try again to enter your master password.'
    PASSWORD_VAR = 'RAVEN_BW_PASSWORD'

    def __init__(self):
        # A key the user exported before starting Raven: keep it out of every other program.
        self.session = os.environ.pop('BW_SESSION', None)
        self.ours = False         # True when Raven did the unlocking, so Raven locks again
        self.waiting = []         # callers waiting for one unlock
        self.idle_timer = 0
        self.lock_minutes = 15
        self.ask_password = None  # set by the window: ask_password(done(password or None))

    def environment(self):
        env = dict(os.environ)
        for var in ('BW_SESSION', 'BW_RAW', 'BW_RESPONSE', 'BW_QUIET', self.PASSWORD_VAR):
            env.pop(var, None)
        env['BW_NOINTERACTION'] = 'true'
        env.update(self.own_environment())
        return env

    def own_environment(self):
        return {'BITWARDENCLI_APPDATA_DIR': self.own_dir} if self.own_dir else {}

    # --- signing in ---------------------------------------------------------------------

    def account(self, done):
        """done({'signed_in', 'email', 'server'}, problem)."""
        def parse(out):
            data = json.loads(out)
            return {'signed_in': data['status'] in ('locked', 'unlocked'),
                    'email': text(data.get('userEmail')),
                    'server': text(data.get('serverUrl')) or 'https://bitwarden.com'}
        self.call(['status'], parse, done)

    def use_server(self, server, done):
        """Sign out of Raven's own copy and point it at a server; done(None, problem)."""
        def signed_out(_value, _problem):  # fails when nobody was signed in, which is fine
            self.forget()
            self.call(['config', 'server', server], lambda out: None, saved)

        def saved(_value, problem):
            if problem:
                done(None, Problem('failed', 'Bitwarden did not accept that address.'))
                return
            # `bw` reports an unreachable server on the side and still ends well.
            run_process([find_tool(self.command), 'status'], self.environment(), self.timeout,
                        reached)

        def reached(status, _out, err):
            if status != 0 or 'unable to fetch serverconfig' in err.lower():
                done(None, Problem('failed', 'Raven could not reach a Bitwarden server at that '
                                             'address. Check it and your connection.'))
            else:
                done(None, None)
        self.call(['logout'], lambda out: None, signed_out)

    def classify(self, err):
        low = err.lower()
        if 'you are not logged in' in low or 'no active account' in low:
            return 'signed_out', f'Bitwarden is signed out. {self.sign_in_help}'
        if 'vault is locked' in low:
            return 'locked', f'Bitwarden is locked. {self.unlock_help}'
        if 'invalid master password' in low:
            return 'locked', 'Bitwarden: that master password was not accepted'
        if 'no totp available' in low:
            return 'no_code', 'Bitwarden: no 2FA code saved in this login'
        if 'premium status is required' in low:
            return 'no_code', 'Bitwarden: 2FA codes from `bw` need a Premium account'
        if 'not found' in low:
            return 'no_item', 'Bitwarden: that login no longer exists'
        return super().classify(err)

    # --- unlocking ----------------------------------------------------------------------

    def touch(self):
        """Restart the idle countdown."""
        if self.idle_timer:
            GLib.source_remove(self.idle_timer)
            self.idle_timer = 0
        if self.session and self.ours:
            self.idle_timer = GLib.timeout_add_seconds(int(self.lock_minutes * 60), self.idle)

    def idle(self):
        self.idle_timer = 0
        self.lock()
        return False

    def forget(self):
        self.session = None
        self.ours = False
        self.touch()

    def lock(self):
        if not (self.session and self.ours):
            return
        self.forget()
        self.call(['lock'], lambda out: None, lambda _v, _p: None)

    def shutdown(self):
        """Lock on the way out. Waits briefly, because the program is about to end."""
        path = find_tool(self.command)
        if not (self.session and self.ours and path):
            return
        self.forget()
        try:
            subprocess.run([path, 'lock'], env=self.environment(), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass

    def unlocked(self, done):
        """done(problem or None) once there is a session key (or none is needed)."""
        if self.session:
            done(None)
            return
        self.waiting.append(done)
        if len(self.waiting) > 1:
            return

        def settle(problem):
            waiting, self.waiting = self.waiting, []
            for callback in waiting:
                callback(problem)

        def parse(out):
            return json.loads(out)['status']

        def status(value, problem):
            if problem:
                settle(problem)
            elif value == 'unlocked':
                settle(None)
            elif value == 'locked' and self.ask_password:
                self.ask_password(entered)
            elif value == 'unauthenticated':
                settle(Problem('signed_out', f'Bitwarden is signed out. {self.sign_in_help}'))
            else:
                settle(Problem('bad_output', 'Bitwarden sent an answer Raven cannot read'))

        def entered(password):
            if not password:
                settle(Problem('cancelled', 'Bitwarden: unlock was cancelled'))
                return
            self.call(['unlock', '--raw', '--nointeraction', '--passwordenv', self.PASSWORD_VAR],
                      session_key, key_received, extra_env={self.PASSWORD_VAR: password})

        def session_key(out):
            key = out.strip()
            if not key or any(c.isspace() for c in key):
                raise ValueError
            return key

        def key_received(key, problem):
            if problem is None:
                self.session, self.ours = key, True
                self.touch()
                # Pick up logins changed elsewhere. Offline, the copy from last time still works.
                self.call(['sync'], lambda out: None, lambda _v, _p: settle(None),
                          extra_env={'BW_SESSION': key})
                return
            elif problem.kind == 'failed':
                problem = Problem('locked', 'Bitwarden did not unlock. Check the master password.')
            settle(problem)

        self.call(['status'], parse, status)

    def secured(self, args, parse, done, retried=False):
        """Unlock if needed, then run a command that reads the vault."""
        def ready(problem):
            if problem:
                done(None, problem)
                return
            env = {'BW_SESSION': self.session} if self.session else {}

            def answered(value, trouble):
                if trouble and trouble.kind == 'locked':
                    self.forget()  # locked somewhere else: ask once more
                    if not retried:
                        self.secured(args, parse, done, retried=True)
                        return
                self.touch()
                done(value, trouble)
            self.call(args, parse, answered, extra_env=env)
        self.unlocked(ready)

    # --- the common methods -------------------------------------------------------------

    def list_logins(self, hosts, done):
        def parse(out):
            found = []
            for i in json.loads(out):
                login = i.get('login')
                if i.get('type') != 1 or not login or i.get('deletedDate'):
                    continue
                if any(host_matches(u.get('uri'), hosts) for u in login.get('uris') or []):
                    user = text(login.get('username'))
                    found.append({'id': text(i['id']), 'name': user or text(i.get('name')),
                                  'user': user, 'updated': text(i.get('revisionDate'))})
            return found
        self.secured(['list', 'items'], parse, done)

    def get_login(self, item_id, done):
        if self.bad_id(item_id, done):
            return

        def parse(out):
            login = json.loads(out)['login']
            return {'username': login.get('username'), 'password': login.get('password')}
        self.secured(['get', 'item', item_id], parse, done)

    def get_code(self, item_id, done):
        if self.bad_id(item_id, done):
            return
        self.secured(['get', 'totp', item_id], lambda out: code_from(out, self), done)


class Rbw(Provider):
    """The unofficial `rbw`. Its own agent keeps the keys and asks with pinentry."""
    key, name, command = 'rbw', 'Bitwarden (rbw)', 'rbw'
    get_it = 'https://github.com/doy/rbw'
    timeout = 180
    sign_in_help = 'Run `rbw config set email you@example.com` and `rbw login` in a terminal.'
    unlock_help = 'Run `rbw unlock` in a terminal.'

    def classify(self, err):
        low = err.lower()
        if 'pinentry cancelled' in low:
            return 'cancelled', f'{self.name}: unlock was cancelled'
        if 'rbw config' in low:
            return 'signed_out', f'{self.name} is not set up. {self.sign_in_help}'
        if 'does not contain a totp secret' in low:
            return 'no_code', f'{self.name}: no 2FA code saved in this login'
        if "couldn't find entry" in low:
            return 'no_item', f'{self.name}: that login no longer exists'
        return super().classify(err)

    def list_logins(self, hosts, done):
        def parse(out):
            found = []
            for i in json.loads(out):
                if i.get('type') != 'Login':
                    continue
                if any(host_matches(u, hosts) for u in i.get('uris') or []):
                    user = text(i.get('user'))
                    found.append({'id': text(i['id']), 'name': user or text(i.get('name')),
                                  'user': user, 'updated': ''})
            return found
        self.call(['list', '--raw'], parse, done)

    def get_login(self, item_id, done):
        if self.bad_id(item_id, done):
            return

        def parse(out):
            data = json.loads(out)['data']
            return {'username': data.get('username'), 'password': data.get('password')}
        self.call(['get', '--raw', item_id], parse, done)

    def get_code(self, item_id, done):
        if self.bad_id(item_id, done):
            return
        self.call(['code', item_id], lambda out: code_from(out, self), done)


class ProtonPass(Provider):
    """Proton's `pass-cli`. An item id here is 'share id/item id'."""
    key, name, command = 'pass', 'Proton Pass', 'pass-cli'
    get_it = 'https://github.com/protonpass/pass-cli'
    sign_in_help = 'Open ⋮ → Password manager to sign in.'
    unlock_help = 'Run `pass-cli session unlock` in a terminal.'

    def environment(self):
        env = dict(os.environ)
        env['PROTON_PASS_NO_UPDATE_CHECK'] = '1'
        env.update(self.own_environment())
        return env

    # 'dbus' is the desktop's keyring and lasts; 'kernel' is emptied by a restart.
    keyring = 'dbus'

    def own_environment(self):
        if not self.own_dir:
            return {}
        return {'PROTON_PASS_SESSION_DIR': self.own_dir, 'PROTON_PASS_LINUX_KEYRING': self.keyring}

    def web_login(self, open_url, done):
        """Sign in through the browser. done(problem or None). Returns a function that stops it."""
        path = find_tool(self.command)
        if path is None:
            done(Problem('missing', f'Proton Pass is not installed. Get it: {self.get_it}'))
            return lambda: None
        launcher = Gio.SubprocessLauncher.new(
            Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE
            | Gio.SubprocessFlags.STDERR_MERGE)
        launcher.set_environ([f'{k}={v}' for k, v in self.environment().items()])
        try:
            proc = launcher.spawnv([path, 'login'])
        except GLib.Error:
            done(Problem('failed', 'Proton Pass: its tool did not start'))
            return lambda: None
        proc.get_stdin_pipe().close(None)
        lines = Gio.DataInputStream.new(proc.get_stdout_pipe())
        seen = {'url': False, 'extra': False, 'stopped': False}

        def got_line(stream, res):
            try:
                line, _size = stream.read_line_finish_utf8(res)
            except (GLib.Error, UnicodeError):
                line = None
            if line is None:
                proc.wait_async(None, ended)
                return
            if 'not included in your current plan' in line.lower():
                seen['plan'] = True
            if 'extra password' in line.lower():
                seen['extra'] = True
            link = re.search(r'https://account\.proton\.me/\S+', line)
            if link and not seen['url'] and not seen['stopped']:
                seen['url'] = True
                open_url(link.group())  # never logged: it carries the sign-in key
            stream.read_line_async(GLib.PRIORITY_DEFAULT, None, got_line)

        def ended(p, res):
            p.wait_finish(res)
            if seen['stopped']:
                return
            if 'plan' in seen:  # Proton approved the sign-in, then its tool signed out again
                done(Problem('plan', 'This Proton account is on a plan without the Proton Pass '
                                     'command-line tool.'))
            elif p.get_if_exited() and p.get_exit_status() == 0:
                done(None)
            elif seen['extra']:
                done(Problem('extra_password', 'Proton Pass wants your extra password'))
            elif not seen['url'] and self.keyring == 'dbus':
                self.keyring = 'kernel'  # no desktop keyring here
                seen['next'] = self.web_login(open_url, done)
            else:
                done(Problem('failed', 'The Proton Pass sign-in did not finish.'))

        def stop():
            seen['stopped'] = True
            if 'next' in seen:
                seen['next']()
            else:
                proc.force_exit()

        lines.read_line_async(GLib.PRIORITY_DEFAULT, None, got_line)
        return stop

    def classify(self, err):
        low = err.lower()
        if 'session is locked' in low or 'sessionlocked' in low:
            return 'locked', f'Proton Pass is locked. {self.unlock_help}'
        if 'requires an authenticated client' in low or 'session has been invalidated' in low:
            return 'signed_out', f'Proton Pass is signed out. {self.sign_in_help}'
        if 'field does not exist: totp' in low:
            return 'no_code', 'Proton Pass: no 2FA code saved in this login'
        return super().classify(err)

    def list_logins(self, hosts, done):
        found = []

        def vaults(out):
            ids = [text(v['share_id']) for v in json.loads(out)['vaults']]
            if not all(SAFE_ID.fullmatch(i) for i in ids):
                raise ValueError
            return ids

        def logins(out):
            for i in json.loads(out)['items']:
                content = i['content']
                login = content['content'].get('Login')
                if login is None or i.get('state') == 'Trashed':
                    continue
                if any(host_matches(u, hosts) for u in login.get('urls') or []):
                    user = self.sign_in_name(login)
                    found.append({'id': f"{text(i['share_id'])}/{text(i['id'])}",
                                  'name': user or text(content.get('title')),
                                  'user': user, 'updated': text(i.get('modify_time'))})

        def next_vault(remaining):
            if not remaining:
                done(found, None)
                return

            def listed(_value, problem):
                if problem:
                    done(None, problem)
                else:
                    next_vault(remaining[1:])
            # Only the full listing carries web addresses. It includes passwords, which are
            # dropped as soon as the matching names are picked out.
            self.call(['item', 'list', f'--share-id={remaining[0]}', '--filter-type=login',
                       '--filter-state=active', '--show-secrets', '--output=json'],
                      logins, listed)

        def got_vaults(ids, problem):
            if problem:
                done(None, problem)
            else:
                next_vault(ids)
        self.call(['vault', 'list', '--output=json'], vaults, got_vaults)

    @staticmethod
    def sign_in_name(login):
        user, email = text(login.get('username')), text(login.get('email'))
        return user if '@' in user or not email else email

    def item_args(self, item_id, done):
        share, _, item = item_id.partition('/') if isinstance(item_id, str) else ('', '', '')
        if self.bad_id(share, done) or self.bad_id(item, done):
            return None
        return [f'--share-id={share}', f'--item-id={item}']

    def get_login(self, item_id, done):
        args = self.item_args(item_id, done)
        if args is None:
            return

        def parse(out):
            login = json.loads(out)['item']['content']['content']['Login']
            return {'username': self.sign_in_name(login) or None,
                    'password': login.get('password')}
        self.call(['item', 'view', *args, '--output=json'], parse, done)

    def get_code(self, item_id, done):
        args = self.item_args(item_id, done)
        if args is None:
            return
        self.call(['item', 'totp', *args, '--field=totp', '--output=json'],
                  lambda out: code_from(text(json.loads(out)['totp']), self), done)


ALL = {p.key: p for p in (OnePassword(), Bitwarden(), Rbw(), ProtonPass())}


def installed():
    return [p for p in ALL.values() if p.available()]


def default(settings):
    """The manager picked in the settings if it is installed, else the first installed one."""
    there = installed()
    for p in there:
        if p.key == settings.get('password_manager'):
            return p
    return there[0] if there else None


def none_installed_text():
    return ('No password manager found. Install one of these: ' + ', '.join(
        f'{p.name} ({p.get_it})' for p in (ALL['op'], ALL['bw'], ALL['pass'])))


def saved_login(info):
    """(provider key, item id) chosen for a tab, or None. Old 'op_item' means 1Password."""
    login = info.get('login')
    if isinstance(login, dict) and login.get('provider') in ALL and login.get('id'):
        return login['provider'], login['id']
    if info.get('op_item'):
        return 'op', info['op_item']
    return None


def remember_login(info, provider_key, item_id):
    info['login'] = {'provider': provider_key, 'id': item_id}
    info.pop('op_item', None)


def switch_login(info, key):
    """Make a tab use another manager, keeping its pick in the old one for switching back."""
    saved = saved_login(info)
    if saved is None or saved[0] == key:
        return
    others = info.setdefault('other_logins', {})
    others[saved[0]] = saved[1]
    info.pop('op_item', None)
    info.pop('login', None)
    if others.get(key):
        remember_login(info, key, others.pop(key))


def login_in(info, key):
    """The item this tab uses in one manager, also when it now fills from another."""
    saved = saved_login(info)
    if saved and saved[0] == key:
        return saved[1]
    return info.get('other_logins', {}).get(key)


def match_logins(accounts, manager, items):
    """Give each tab without a pick the saved login that has the tab's own name."""
    by_name = {same_login_key(i['name']): i['id'] for i in newest_per_name(items)}
    for account in accounts:
        found = by_name.get(same_login_key(account.info['label']))
        if found and not saved_login(account.info):
            remember_login(account.info, manager.key, found)


def same_login_key(name):
    """'User@proton.me' and 'user' count as the same login; 'user@work.example' does not."""
    name = (name or '').strip().lower()
    user, at, domain = name.partition('@')
    mail = ('proton.me', 'protonmail.com', 'pm.me', 'gmail.com', 'googlemail.com')
    return user if at and domain in mail else name


def newest_per_name(items):
    """A manager can hold several items for one address: keep the most recently changed."""
    newest = {}
    for i in items:
        # Without a user name, the title alone does not show that two items are the same.
        k = same_login_key(i['user']) if i['user'] else i['id']
        if k not in newest or i['updated'] > newest[k]['updated']:
            newest[k] = i
    return list(newest.values())
