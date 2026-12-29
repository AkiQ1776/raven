# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stand-ins for op, bw, rbw and pass-cli with made-up logins.

Installed under each tool's name. Behaviour comes from state.json next to the script; every run
is recorded in calls.jsonl. Command shapes and JSON field names follow each tool's docs and
source, but these are not the real tools.
"""
import json
import os
import sys
import time
from pathlib import Path

# id, user name, title, web addresses, password, has 2FA, changed
LOGINS = [
    ('p1', 'ann@proton.me', 'Proton', ['https://account.proton.me/login'], 'PW-ann', True, '2'),
    ('p1old', 'ann', 'Proton old', ['proton.me'], 'PW-ann-old', False, '1'),
    ('p2', 'bob@proton.me', 'Second', ['https://proton.me'], 'PW-bob', False, '1'),
    ('g1', 'cat@gmail.com', 'Google', ['https://accounts.google.com/x'], 'PW-cat', True, '1'),
    ('g2', 'cat@work.example', 'Work', ['google.com'], 'PW-work', False, '1'),
    ('bad1', 'eve1', 'Evil', ['https://proton.me.evil.example/'], 'PW-evil1', False, '1'),
    ('bad2', 'eve2', 'Evil', ['https://evilproton.me'], 'PW-evil2', False, '1'),
    ('bad3', 'eve3', 'Evil', ['https://evil.example/?u=https://proton.me'], 'PW-evil3', False, '1'),
    ('bad4', 'eve4', 'Evil', ['https://proton.me@evil.example/'], 'PW-evil4', False, '1'),
    ('bad5', 'eve5', 'Evil', ['ftp://proton.me/'], 'PW-evil5', False, '1'),
    ('bad6', 'eve6', 'Evil', ['https://[broken'], 'PW-evil6', False, '1'),
    ('none', 'nourl', 'No address', [], 'PW-nourl', False, '1'),
]
CODE = '314159'
MASTER = 'MASTER-hunter2'
SESSION = 'SESSIONKEY+abc/def=='
SECRETS = [MASTER, SESSION, CODE] + [row[4] for row in LOGINS]

HERE = Path(sys.argv[0]).resolve().parent


def state():
    try:
        return json.loads((HERE / 'state.json').read_text())
    except OSError:
        return {}


def save(**changes):
    (HERE / 'state.json').write_text(json.dumps({**state(), **changes}))


def fail(message, status=1):
    # Real tools might repeat what they were working on: Raven must never pass this on.
    print(message + ' [debug ' + MASTER + ' PW-ann]', file=sys.stderr)
    sys.exit(status)


def out(value):
    print(value if isinstance(value, str) else json.dumps(value))


def find(item_id):
    for row in LOGINS:
        if row[0] == item_id:
            return row
    return None


def option(args, name):
    return next((a.split('=', 1)[1] for a in args if a.startswith(name + '=')), None)


def op(args, mode):
    if mode == 'signed_out':
        fail('[ERROR] you are not currently signed in')
    if mode == 'cancelled':
        fail('[ERROR] authorization prompt dismissed, please try again')
    if args[:2] == ['item', 'list']:
        assert args[2:] == ['--categories', 'Login', '--format', 'json']
        out([{'id': i, 'title': t, 'additional_information': u, 'updated_at': c,
              'urls': [{'href': h} for h in urls]} for i, u, t, urls, _p, _o, c in LOGINS])
        return
    assert args[:2] == ['item', 'get']
    row = find(args[2]) or fail('[ERROR] item not found in this account')
    if args[3:] == ['--otp']:
        out(CODE if row[5] else fail('[ERROR] item has no one-time password field'))
        return
    assert args[3:] == ['--fields', 'label=username,label=password', '--reveal', '--format',
                        'json']
    out([{'id': 'username', 'label': 'username', 'value': row[1]},
         {'id': 'password', 'label': 'password', 'value': row[4]}])


def bw_item(row):
    i, user, title, urls, password, totp, changed = row
    return {'object': 'item', 'id': i, 'type': 1, 'name': title, 'revisionDate': changed,
            'login': {'username': user, 'password': password,
                      'totp': 'SEED' if totp else None,
                      'uris': [{'uri': u, 'match': None} for u in urls]}}


def bw(args, mode):
    env = os.environ
    status = state().get('bw_status', 'locked')
    if env.get('BITWARDENCLI_APPDATA_DIR') and not state().get('bw_own_in'):
        status = 'unauthenticated'  # a sign-in folder nobody has used yet
    if mode == 'signed_out':
        status = 'unauthenticated'
    if args == ['status']:
        if 'down' in state().get('bw_server', ''):
            print('Unable to fetch ServerConfig from it FetchError', file=sys.stderr)
        out({'serverUrl': state().get('bw_server'), 'lastSync': None, 'status': status,
             **({} if status == 'unauthenticated' else {'userEmail': 'ann@example.com'})})
        return
    if args[:2] == ['config', 'server']:
        assert status == 'unauthenticated'
        save(bw_server=args[2])
        return
    if args == ['logout'] and status != 'unauthenticated':
        save(bw_own_in=False)
        return
    if args == ['login']:
        save(bw_own_in=True)
        out('export BW_SESSION="' + SESSION + '"')
        return
    if status == 'unauthenticated':
        fail('You are not logged in.')
    if args[0] == 'unlock':
        assert args[1:4] == ['--raw', '--nointeraction', '--passwordenv']
        if env.get(args[4]) != MASTER:
            fail('Invalid master password.')
        out(SESSION)
        return
    if args == ['lock']:
        save(bw_locked=state().get('bw_locked', 0) + 1)
        out('Your vault is locked.')
        return
    assert env.get('BW_NOINTERACTION') == 'true'
    if env.get('BW_SESSION') != SESSION or mode == 'locked':
        fail('Vault is locked.')
    if args == ['sync']:
        return
    if args == ['list', 'items']:
        out([bw_item(r) for r in LOGINS] + [{'id': 'note', 'type': 2, 'name': 'note'}])
        return
    assert args[0] == 'get' and args[1] in ('item', 'totp')
    row = find(args[2]) or fail('Not found.')
    if args[1] == 'item':
        out(bw_item(row))
    else:
        out(CODE if row[5] else fail('No TOTP available for this login.'))


def rbw(args, mode):
    if mode == 'signed_out':
        fail('ERROR: Before using rbw, you must configure it. Run:\n    rbw config set email')
    if mode == 'cancelled':
        fail('rbw unlock: failed to read password from pinentry: pinentry cancelled')
    if args == ['list', '--raw']:
        out([{'id': i, 'name': t, 'user': u, 'folder': None, 'uris': urls, 'type': 'Login'}
             for i, u, t, urls, _p, _o, _c in LOGINS]
            + [{'id': 'note', 'name': 'n', 'user': None, 'uris': None, 'type': 'Note'}])
        return
    if args[:2] == ['get', '--raw']:
        row = find(args[2]) or fail("rbw get: couldn't find entry for 'x'")
        out({'id': row[0], 'name': row[2], 'folder': None, 'fields': [], 'notes': None,
             'history': [], 'data': {'username': row[1], 'password': row[4], 'totp': None,
                                     'uris': [{'uri': u, 'match_type': None} for u in row[3]]}})
        return
    assert args[0] == 'code'
    row = find(args[1])
    out(CODE if row[5] else fail('rbw code: entry does not contain a totp secret'))


def pass_cli(args, mode):
    if args == ['login']:
        if os.environ.get('PROTON_PASS_LINUX_KEYRING') == state().get('no_keyring', 'none'):
            fail('Error accessing credential: NoStorageAccess')
        print('Please open the following URL in your browser to complete authentication:\n\n'
              'https://account.proton.me/desktop/login?app=pass#SIGNINKEY\n', flush=True)
        if mode == 'extra':
            fail('Enter Pass extra password: not a terminal')
        if mode == 'free_plan':
            print('CLI access is not included in your current plan', file=sys.stderr)
            sys.exit(state().get('free_plan_exit', 1))
        if mode == 'waiting':
            time.sleep(30)
        save(**{'pass-cli': 'ok'})
        return
    if mode in ('signed_out', 'free_plan'):
        fail('Error: This operation requires an authenticated client')
    if mode == 'locked':
        fail('Session is locked. Please unlock your session and try again.\n'
             'Error: Could not perform operation. Reason: SessionLocked')
    assert args[-1] == '--output=json'
    if args[:2] == ['vault', 'list']:
        out({'vaults': [{'name': 'Personal', 'vault_id': 'v1', 'share_id': 'sh1=='},
                        {'name': 'Other', 'vault_id': 'v2', 'share_id': 'sh2=='}]})
        return

    def item(row, share):
        i, user, title, urls, password, totp, changed = row
        login = {'email': user if '@' in user else '', 'username': '' if '@' in user else user,
                 'password': password, 'urls': urls, 'totp_uri': 'SEED' if totp else '',
                 'passkeys': [], 'autofill_urls': []}
        return {'id': i, 'share_id': share, 'vault_id': 'v', 'state': 'Active', 'flags': [],
                'create_time': '2026-01-01T00:00:00', 'modify_time': changed,
                'content': {'title': title, 'note': '', 'item_uuid': 'u', 'extra_fields': [],
                            'content': {'Login': login}}}

    if args[:2] == ['item', 'list']:
        assert args[3:6] == ['--filter-type=login', '--filter-state=active', '--show-secrets']
        share = option(args, '--share-id')
        rows = LOGINS[:6] if share == 'sh1==' else LOGINS[6:]
        out({'items': [item(r, share) for r in rows], 'folders': []})
        return
    row = find(option(args, '--item-id')) or fail('Error: Error retrieving item')
    share = option(args, '--share-id')
    if args[:2] == ['item', 'view']:
        out({'item': item(row, share), 'attachments': []})
        return
    assert args[:2] == ['item', 'totp'] and option(args, '--field') == 'totp'
    out({'totp': CODE} if row[5] else fail('Error: Field does not exist: totp'))


def main():
    name, args = Path(sys.argv[0]).name, sys.argv[1:]
    with open(HERE / 'calls.jsonl', 'a') as log:
        log.write(json.dumps({'tool': name, 'args': args, 'env': dict(os.environ)}) + '\n')
    mode = state().get(name, 'ok')
    if mode == 'broken':
        print('{"oops": "PW-ann ' + MASTER)
    elif mode == 'wrong_shape':
        print('[1, 2]' if args[:1] != ['status'] else '[]')
    elif mode == 'hang':
        time.sleep(30)
    else:
        {'op': op, 'bw': bw, 'rbw': rbw, 'pass-cli': pass_cli}[name](args, mode)


if __name__ == '__main__':
    main()
