# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Password manager layer against stand-in tools. Needs PyGObject, no display, no network.

PATH and HOME point only at throwaway folders, so installed password managers are never run.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'app'), str(ROOT / 'tests')]
import fake_tools as fake  # noqa: E402

try:
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Notify', '0.7')
    from gi.repository import GLib
    import raven_providers as P
    import raven_fill
    import raven_loginall
except (ImportError, ValueError):  # no PyGObject or GTK typelibs on this system
    P = None

PROTON = ('proton.me',)
TOOLS = ('op', 'bw', 'rbw', 'pass-cli')


def wait(start, timeout=20):
    """Run start(callback) in a GLib loop and return the callback's arguments."""
    loop, got = GLib.MainLoop(), []
    start(lambda *a: (got.append(a), loop.quit()))
    if not got:
        timer = GLib.timeout_add_seconds(timeout, loop.quit)
        loop.run()
        if got:
            GLib.source_remove(timer)
    assert got, 'no answer'
    return got[0]


def spin(seconds):
    loop = GLib.MainLoop()
    GLib.timeout_add(int(seconds * 1000), loop.quit)
    loop.run()


@unittest.skipUnless(P, 'needs PyGObject')
class Base(unittest.TestCase):
    def setUp(self):
        # Some PyGObject releases warn about asyncio on every main loop.
        warnings.filterwarnings('ignore', category=DeprecationWarning, module=r'gi\.')
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = Path(self.tmp.name) / 'bin'
        self.bin.mkdir()
        home = Path(self.tmp.name) / 'home'
        home.mkdir()
        env = mock.patch.dict(os.environ, {'PATH': str(self.bin), 'HOME': str(home)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.install(*TOOLS)
        self.fresh_bitwarden()

    def install(self, *names):
        source = (ROOT / 'tests/fake_tools.py').read_text()
        for name in names:
            path = self.bin / name
            path.write_text(f'#!{sys.executable}\n{source}')
            path.chmod(0o755)

    def fresh_bitwarden(self, password=fake.MASTER):
        self.asked = []
        bw = P.Bitwarden()
        bw.ask_password = lambda done: (self.asked.append(1), done(password))
        P.ALL['bw'] = bw
        self.addCleanup(bw.forget)
        return bw

    def mode(self, **modes):
        path = self.bin / 'state.json'
        old = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**old, **modes}))

    def calls(self):
        path = self.bin / 'calls.jsonl'
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def ids(self, key, items):
        return sorted(i['id'].split('/')[-1] for i in items)

    def check_no_secret_in_arguments(self):
        for call in self.calls():
            for secret in fake.SECRETS:
                self.assertNotIn(secret, ' '.join(call['args']), call['tool'])


class Managers(Base):
    KEYS = ('op', 'bw', 'rbw', 'pass')
    TOOL = {'op': 'op', 'bw': 'bw', 'rbw': 'rbw', 'pass': 'pass-cli'}

    def item(self, key, item_id):
        share = 'sh1==' if item_id in ('p1', 'p1old', 'p2', 'g1', 'g2', 'bad1') else 'sh2=='
        return f'{share}/{item_id}' if key == 'pass' else item_id

    def list_(self, key, hosts=PROTON):
        return wait(lambda cb: P.ALL[key].list_logins(hosts, cb))

    def login(self, key, item_id):
        return wait(lambda cb: P.ALL[key].get_login(self.item(key, item_id), cb))

    def code(self, key, item_id):
        return wait(lambda cb: P.ALL[key].get_code(self.item(key, item_id), cb))

    def test_only_logins_for_the_real_host(self):
        for key in self.KEYS:
            with self.subTest(key):
                items, problem = self.list_(key)
                self.assertIsNone(problem)
                self.assertEqual(self.ids(key, items), ['p1', 'p1old', 'p2'])
                # Several logins for one site stay apart; old copies of one address do not.
                names = sorted(i['name'] for i in P.newest_per_name(items))
                self.assertEqual(names, ['ann@proton.me', 'bob@proton.me'])
                google, _ = self.list_(key, ('google.com',))
                self.assertEqual(len(P.newest_per_name(google)), 2)
                for i in items:
                    self.assertNotIn('password', i)
        self.check_no_secret_in_arguments()

    def test_login_and_code(self):
        for key in self.KEYS:
            with self.subTest(key):
                self.assertEqual(self.login(key, 'p1'),
                                 ({'username': 'ann@proton.me', 'password': 'PW-ann'}, None))
                self.assertEqual(self.login(key, 'p1old')[0]['username'], 'ann')
                self.assertEqual(self.code(key, 'p1'), (fake.CODE, None))
                value, problem = self.code(key, 'p2')
                self.assertIsNone(value)
                self.assertEqual(problem.kind, 'no_code', problem.text)
        self.check_no_secret_in_arguments()

    def test_failures_are_named_and_carry_no_tool_output(self):
        cases = [('op', 'signed_out', 'signed_out'), ('op', 'cancelled', 'cancelled'),
                 ('bw', 'signed_out', 'signed_out'), ('rbw', 'signed_out', 'signed_out'),
                 ('rbw', 'cancelled', 'cancelled'), ('pass', 'signed_out', 'signed_out'),
                 ('pass', 'locked', 'locked')]
        cases += [(k, m, 'bad_output') for k in self.KEYS for m in ('broken', 'wrong_shape')]
        for key, mode, kind in cases:
            with self.subTest(f'{key} {mode}'):
                self.fresh_bitwarden()
                (self.bin / 'state.json').write_text(json.dumps({self.TOOL[key]: mode}))
                for value, problem in (self.list_(key), self.login(key, 'p1')):
                    self.assertIsNone(value)
                    self.assertEqual(problem.kind, kind, problem.text)
                    self.assertIn(P.ALL[key].name, problem.text)
                    for secret in fake.SECRETS:
                        self.assertNotIn(secret, problem.text)
                    self.assertIsNone(problem.__context__)

    def test_not_installed_timeout_and_bad_ids(self):
        for key in self.KEYS:
            with self.subTest(key):
                self.fresh_bitwarden()
                self.mode(**{self.TOOL[key]: 'hang'})
                with mock.patch.object(P.ALL[key], 'timeout', 1):
                    self.assertEqual(self.list_(key)[1].kind, 'timeout')
                before = len(self.calls())
                for bad in ('--help', '', None, 'a b', '-x/y'):
                    value, problem = wait(lambda cb: P.ALL[key].get_login(bad, cb))
                    self.assertEqual(problem.kind, 'no_item', bad)
                self.assertEqual(len(self.calls()), before)
                (self.bin / self.TOOL[key]).unlink()
                self.assertFalse(P.ALL[key].available())
                self.assertEqual(self.list_(key)[1].kind, 'missing')

    def test_gone_item(self):
        for key in ('bw', 'rbw'):
            self.assertEqual(self.login(key, 'zzz')[1].kind, 'no_item')

    def test_per_user_install_folder_is_searched(self):
        local = Path(os.environ['HOME']) / '.local/bin'
        local.mkdir(parents=True)
        shutil.move(self.bin / 'pass-cli', local / 'pass-cli')
        self.assertTrue(P.ALL['pass'].available())


class Unlocking(Base):
    def list_(self):
        return wait(lambda cb: P.ALL['bw'].list_logins(PROTON, cb))

    def test_password_and_key_go_only_where_needed(self):
        self.assertIsNone(self.list_()[1])
        self.assertIsNone(self.list_()[1])
        self.assertEqual(len(self.asked), 1)
        wait(lambda cb: P.ALL['op'].list_logins(PROTON, cb))
        for call in self.calls():
            env = call['env']
            unlocking = call['args'][0] == 'unlock'
            self.assertEqual(fake.MASTER in env.values(), unlocking, call['args'])
            reading = call['tool'] == 'bw' and call['args'][0] in ('list', 'get', 'sync')
            self.assertEqual(fake.SESSION in env.values(), reading, call['args'])
        self.assertNotIn(fake.SESSION, os.environ.values())
        self.assertNotIn(fake.MASTER, os.environ.values())
        self.check_no_secret_in_arguments()

    def test_two_callers_share_one_prompt(self):
        answers = []
        held = []
        bw = P.ALL['bw']
        bw.ask_password = held.append
        bw.list_logins(PROTON, lambda *a: answers.append(a))
        bw.list_logins(PROTON, lambda *a: answers.append(a))
        while not held:
            spin(0.05)
        spin(0.2)
        self.assertEqual(len(held), 1)
        held[0](fake.MASTER)
        for _ in range(100):
            if len(answers) == 2:
                break
            spin(0.05)
        self.assertEqual([a[1] for a in answers], [None, None])

    def test_cancel_and_wrong_password(self):
        for password, kind in ((None, 'cancelled'), ('nope', 'locked')):
            self.fresh_bitwarden(password)
            value, problem = self.list_()
            self.assertEqual(problem.kind, kind, problem.text)
            self.assertIsNone(P.ALL['bw'].session)

    def test_locked_elsewhere_asks_once_more(self):
        bw = P.ALL['bw']
        bw.session, bw.ours = 'stale', True
        self.assertIsNone(self.list_()[1])
        self.assertEqual(len(self.asked), 1)
        self.mode(bw='locked')
        self.assertEqual(self.list_()[1].kind, 'locked')

    def locks(self):
        return sum(1 for c in self.calls() if c['args'] == ['lock'])

    def test_locks_after_idle_time(self):
        P.ALL['bw'].lock_minutes = 1 / 60
        self.list_()
        spin(2.5)
        self.assertEqual(self.locks(), 1)
        self.assertIsNone(P.ALL['bw'].session)

    def test_locks_on_quit_only_what_it_unlocked(self):
        self.list_()
        P.ALL['bw'].shutdown()
        self.assertEqual(self.locks(), 1)
        P.ALL['bw'].shutdown()
        self.assertEqual(self.locks(), 1)
        os.environ['BW_SESSION'] = fake.SESSION  # exported by the user before Raven started
        bw = self.fresh_bitwarden()
        self.assertNotIn('BW_SESSION', os.environ)
        self.assertIsNone(self.list_()[1])
        self.assertEqual(self.asked, [])
        bw.lock()
        bw.shutdown()
        self.assertEqual(self.locks(), 1)


class SigningIn(Base):
    def test_server_addresses(self):
        for typed, clean in (('vault.example.com', 'https://vault.example.com'),
                             (' https://Vault.example.com/ ', 'https://vault.example.com'),
                             ('https://home.example:8443/bw/', 'https://home.example:8443/bw')):
            self.assertEqual(P.clean_server(typed), clean)
        for bad in ('', 'http://vault.example.com', '--help', 'https://', 'https://u:p@a.example',
                    'https://a.example/?q=1', 'https://a.example/#x', 'https://a b.example',
                    'https://a.example:port', 'file:///etc/passwd'):
            self.assertIsNone(P.clean_server(bad), bad)

    def test_own_bitwarden_server_leaves_the_terminal_sign_in_alone(self):
        bw = P.ALL['bw']
        bw.own_dir = str(self.bin / 'own')
        value, problem = wait(lambda cb: bw.use_server('https://vault.example.com', cb))
        self.assertIsNone(problem)
        account, _ = wait(bw.account)
        self.assertEqual(account, {'signed_in': False, 'email': '',
                                   'server': 'https://vault.example.com'})
        self.assertEqual(self.list_kind(), 'signed_out')
        for call in self.calls():
            self.assertEqual(call['env']['BITWARDENCLI_APPDATA_DIR'], bw.own_dir)
        _, problem = wait(lambda cb: bw.use_server('https://down.example.com', cb))
        self.assertIn('could not reach', problem.text)

    def list_kind(self):
        problem = wait(lambda cb: P.ALL['bw'].list_logins(PROTON, cb))[1]
        return problem and problem.kind

    def test_terminal_login_hides_the_session_key(self):
        bw = P.ALL['bw']
        bw.own_dir = str(self.bin / 'own')
        result = self.bin / 'result'
        ran = subprocess.run(bw.terminal_login(str(result)), stdin=subprocess.DEVNULL,
                             capture_output=True, text=True,
                             env={**os.environ, 'PATH': f'{self.bin}:/usr/bin:/bin'})
        self.assertEqual(result.read_text().strip(), '0', ran.stderr)
        self.assertNotIn(fake.SESSION, ran.stdout + ran.stderr)
        self.assertIsNone(self.list_kind())

    def web_login(self, stop=False):
        manager, urls = P.ProtonPass(), []
        manager.own_dir = str(self.bin / 'own')
        problem = wait(lambda cb: manager.web_login(urls.append, cb))[0]
        return manager, urls, problem

    def test_proton_pass_browser_login(self):
        self.mode(**{'pass-cli': 'signed_out'})
        manager, urls, problem = self.web_login()
        self.assertIsNone(problem)
        self.assertEqual(urls, ['https://account.proton.me/desktop/login?app=pass#SIGNINKEY'])
        self.assertEqual(manager.keyring, 'dbus')

    def test_proton_pass_without_a_desktop_keyring(self):
        self.mode(no_keyring='dbus')
        manager, urls, problem = self.web_login()
        self.assertIsNone(problem)
        self.assertEqual((manager.keyring, len(urls)), ('kernel', 1))

    def test_proton_pass_on_a_free_plan_says_so(self):
        for status in (0, 1):  # signed in, then signed out again by the tool
            self.mode(**{'pass-cli': 'free_plan', 'free_plan_exit': status})
            self.assertEqual(self.web_login()[2].kind, 'plan')

    def test_proton_pass_extra_password_and_stopping(self):
        self.mode(**{'pass-cli': 'extra'})
        self.assertEqual(self.web_login()[2].kind, 'extra_password')
        self.mode(**{'pass-cli': 'waiting'})
        manager, urls, ended = P.ProtonPass(), [], []
        stop = manager.web_login(urls.append, ended.append)
        for _ in range(100):
            if urls:
                break
            spin(0.05)
        stop()
        spin(0.3)
        self.assertEqual((len(urls), ended), (1, []))


class Choices(Base):
    def test_switching_manager_and_back(self):
        info = {'op_item': 'abc'}
        P.switch_login(info, 'bw')
        self.assertIsNone(P.saved_login(info))
        P.remember_login(info, 'bw', 'b1')
        P.switch_login(info, 'op')
        self.assertEqual(P.saved_login(info), ('op', 'abc'))
        P.switch_login(info, 'bw')
        self.assertEqual(P.saved_login(info), ('bw', 'b1'))

    def test_old_entries_mean_1password(self):
        info = {'op_item': 'abc'}
        self.assertEqual(P.saved_login(info), ('op', 'abc'))
        P.remember_login(info, 'pass', 's/i')
        self.assertEqual(info, {'login': {'provider': 'pass', 'id': 's/i'}})
        self.assertEqual(P.saved_login(info), ('pass', 's/i'))
        self.assertIsNone(P.saved_login({}))
        self.assertEqual(P.saved_login({'login': {'provider': '?', 'id': 1}, 'op_item': 'a'}),
                         ('op', 'a'))

    def test_default_manager(self):
        self.assertEqual(P.default({}).key, 'op')
        self.assertEqual(P.default({'password_manager': 'rbw'}).key, 'rbw')
        for name in ('op', 'bw', 'rbw'):
            (self.bin / name).unlink()
        self.assertEqual(P.default({'password_manager': 'op'}).key, 'pass')
        (self.bin / 'pass-cli').unlink()
        self.assertIsNone(P.default({}))
        for word in ('1Password', 'Bitwarden', 'Proton Pass', 'https://'):
            self.assertIn(word, P.none_installed_text())

    def test_same_login(self):
        self.assertEqual(P.same_login_key('User@proton.me'), P.same_login_key('user'))
        self.assertNotEqual(P.same_login_key('user@work.example'), P.same_login_key('user'))


    def test_logins_are_found_by_name_and_kept_per_manager(self):
        tabs = [Tab('ann@proton.me', {'op_item': 'abc'}), Tab('Work mail', {}),
                Tab('bob@proton.me', {})]
        P.match_logins(tabs, P.ALL['bw'], [
            {'id': 'b1', 'name': 'ann@proton.me', 'user': 'ann@proton.me', 'updated': '1'},
            {'id': 'b2', 'name': 'bob', 'user': 'bob', 'updated': '1'}])
        self.assertEqual([P.saved_login(t.info) for t in tabs], [('op', 'abc'), None, ('bw', 'b2')])
        P.switch_login(tabs[0].info, 'bw')
        self.assertEqual(P.login_in(tabs[0].info, 'op'), 'abc')
        self.assertIsNone(P.login_in(tabs[0].info, 'bw'))


class Tab:
    """Enough of an account for 'Log in to all', with a pretend page."""

    def __init__(self, label, info, service='proton'):
        self.info = {'id': label, 'service': service, 'label': label, **info}
        self.service = {'app_hosts': ('account.proton.me',)}
        self.awake = True
        self.uri = 'https://account.proton.me/login'
        self.step = 'username'
        self.view = mock.Mock(get_uri=lambda: self.uri)


class LogInToAll(Base):
    def run_all(self, tabs):
        by_view = {t.view: t for t in tabs}
        self.filled, toasts = [], []

        def page(view, script, done):
            tab = by_view[view]
            if script == raven_fill.DETECT_JS:
                return done(tab.step)
            if script == raven_loginall.SUBMIT_JS:
                tab.step = {'username': 'password', 'password': 'otp'}.get(tab.step, 'none')
                if tab.step == 'none':
                    tab.uri = 'https://mail.proton.me/u/0/inbox'
                return done('clicked')
            self.filled.append((tab.info['label'], script))
            done('ok')

        app = mock.Mock(accounts=tabs, current=tabs[0])
        with mock.patch.object(raven_fill, '_js', page), \
                mock.patch.object(raven_fill, '_toast', lambda *a: toasts.append(' '.join(a))), \
                mock.patch.object(raven_loginall, 'POLL_S', 1), \
                mock.patch.object(raven_loginall, 'logged_in_on_disk', lambda *a: False):
            loop = GLib.MainLoop()
            app.login_all_done.side_effect = lambda _run: loop.quit()
            run = raven_loginall.LoginAll(app, None)
            GLib.idle_add(lambda: run.start() or False)
            GLib.timeout_add_seconds(40, loop.quit)
            loop.run()
        return run, '\n'.join(toasts)

    def test_all_managers_together_including_an_old_entry(self):
        tabs = [Tab('one', {'op_item': 'p1'}),
                Tab('two', {'login': {'provider': 'bw', 'id': 'p1'}}),
                Tab('three', {'login': {'provider': 'rbw', 'id': 'p1'}}),
                Tab('four', {'login': {'provider': 'pass', 'id': 'sh1==/p1'}}),
                Tab('five', {})]
        run, toasts = self.run_all(tabs)
        self.assertEqual(run.ok, ['one', 'two', 'three', 'four'], toasts)
        self.assertEqual(run.no_item, ['five'])
        self.assertEqual(len(self.filled), 12)
        for name in ('1Password', 'Bitwarden', 'Proton Pass'):
            self.assertIn(name, toasts)
        for secret in fake.SECRETS:
            self.assertNotIn(secret, toasts)
        self.check_no_secret_in_arguments()

    def test_a_cancelled_unlock_is_asked_once(self):
        self.fresh_bitwarden(None)
        saved = {'login': {'provider': 'bw', 'id': 'p1'}}
        run, toasts = self.run_all([Tab('a', dict(saved)), Tab('b', dict(saved))])
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(run.ok, [])
        self.assertEqual(len(run.stuck), 2, toasts)


if __name__ == '__main__':
    unittest.main()
