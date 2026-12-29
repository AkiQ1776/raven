# Contributing

## Bug reports

Include your distro and desktop, your password manager and its CLI version, and what you clicked. Remove passwords, codes, session keys, server addresses and email addresses, from screenshots too.

## Password managers

They're all in `app/raven_providers.py`, one class each. `OnePassword` is the shortest one to copy.

- `list_logins(hosts, done)`: saved logins for these hosts
- `get_login(item_id, done)`: user name and password
- `get_code(item_id, done)`: current 2FA code

To add one, write the class, add it to `ALL` in the same file and to `CHOICES` in `app/raven_setup.py`. For the tests, add a fake version of its tool to `tests/fake_tools.py` and its key to `KEYS` and `TOOL` in `tests/test_providers.py`.

A few rules, since this handles people's logins:

- No passwords, session keys or codes in command arguments, logs or messages
- Match logins with `host_matches`, so lookalike sites get nothing
- Use `call` to run tools, so the window doesn't freeze
- No tracking or new network connections

## Testing

```sh
./install.sh
/usr/bin/python3 -m unittest discover -s tests
```

The tests don't touch your real password manager. In the pull request, say what you tried with a real account.
