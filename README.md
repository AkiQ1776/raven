# Raven

A small Linux app that keeps several Proton Mail and Gmail accounts in one window.
Raven shows the normal Proton and Google web pages. Each account has its own sign-in, kept apart
from the others.

Raven is an independent project. It is **not affiliated with or endorsed by Proton or Google**.
Proton, Proton Mail, Google and Gmail are trademarks of their owners.

> **Early release.** Real sign-in on Proton and Google is untested in this version.

## What it does

- Many accounts in one window, with a Mail and Calendar switch for each.
- New mail: a popup, a sound, and an unread count on the tray icon.
- Each account's web page runs in its own sandbox (a locked-down space).
- Attachments are saved to `Downloads/Raven Quarantine`. They are never opened or run for you.
- Links in emails open in your normal web browser.
- Camera, microphone and location requests are refused.
- Optional: fill sign-ins from 1Password, Bitwarden or Proton Pass.

## Install

You need Linux with a desktop: Arch, Debian 12 or newer, Ubuntu 24.04 or newer, Fedora, or a
system based on one of them. It has only been run on an Arch-based system so far.

1. Download Raven and unpack it (or clone it with git).
2. Open a terminal in the Raven folder.
3. Run:

```
./install.sh
```

To have Raven start (hidden in the tray) when you log in, run `./install.sh --autostart` instead.

The installer lists any missing system packages and shows the command it will use. It asks
before it installs anything. Then it adds **Raven** to your app menu. Run it again to update;
your accounts stay.

### Optional: a password manager

Raven can fill sign-ins from a password manager's command-line tool. You install it yourself;
Raven never does. Save each login with its web address (for example `https://account.proton.me`
or `https://accounts.google.com`). Logins without a matching address are not shown.

**1Password**

1. Get the tool: [1Password CLI](https://www.1password.dev/cli/get-started).
2. In the 1Password app, sign in and turn on **Settings → Developer → Integrate with 1Password
   CLI**.
3. Click **Fill in** and choose it. The 1Password app asks you to unlock.

**Bitwarden**, with the official `bw`

1. Get the tool: [Bitwarden CLI](https://bitwarden.com/help/cli/).
2. In Raven, pick **Bitwarden**, or **Bitwarden on my own server** for a self-hosted Bitwarden or
   Vaultwarden (https only). A terminal window opens for the sign-in.
3. Click **Fill in** and choose it. Raven asks for your master password in its own box.

This sign-in is Raven's own, apart from any `bw login` you did in a terminal.

Raven gives the password to `bw` through an environment variable of that one command, and keeps
the session key in memory only. It locks `bw` after 15 idle minutes and when you quit.
Unlocking in Raven ends the session key you may have in an open terminal. 2FA codes from `bw`
need Bitwarden Premium.

**Bitwarden**, with the unofficial [`rbw`](https://github.com/doy/rbw) (1.15.0 or newer)

1. Install `rbw`.
2. Run `rbw config set email you@example.com`, then `rbw login` (see its README if Bitwarden's
   server asks you to run `rbw register` first). Run `rbw sync` after you change logins.
3. Click **Fill in** and choose it. `rbw` asks with its own password window (pinentry).

Raven never sees your master password. `rbw`'s own settings decide when it locks.

**Proton Pass**

1. You need a paid Proton Pass plan; Proton does not allow its CLI on Proton Free.
   Get the tool: [Proton Pass CLI](https://github.com/protonpass/pass-cli).
2. In Raven, pick **Proton Pass** and sign in in your browser.
3. Click **Fill in** and choose it.

Raven does not ask for any Proton password. If you set a session lock, run
`pass-cli session unlock` in a terminal. To find web addresses, Raven has to read the full list
of logins in your vaults, passwords included; it drops the passwords at once. Proton counts
those logins as read. Logins shared with you one at a time, outside a vault, are not found.

**More than one?** Click **Fill in** and choose one. Raven asks
which one to use when it first starts; change it under **⋮ → Password manager**. It is saved in `~/.config/raven/settings.json` as
`password_manager` (`op`, `bw`, `rbw` or `pass`). `bw_lock_minutes` sets the idle time for `bw`.

## Use

Open Raven from the app menu. Sign in to each account as you would in a browser.

| Button | What it does |
|---|---|
| **Proton Mail ▾** / **Gmail ▾** | List that service's accounts. Click to open, drag to reorder, right-click for options. |
| **←** / **→** | Go back and forward in the current account, like mouse buttons 4 and 5. |
| **Mail** / **Calendar** | Switch the current account between mail and calendar. |
| **Fill in ▾** | Choose a password manager to fill in the sign-in on the page. Ctrl+Shift+L uses this account's last one straight away. |
| **Sign in to all ▾** | Choose a password manager and sign in to every signed-out account from it. |
| **+** | Add an account, or one for every login saved in a password manager. |
| **⋮** | Rename, move, keep awake, remove, quit. |

- Closing the window hides Raven; it keeps running. To stop it, use **⋮ → Quit Raven**
  (Ctrl+Q) or the tray icon.
- **Awake** accounts always run, so they can notify you. Each one uses a few hundred MB of memory.
  **Sleeping** accounts (💤) load only when you open them.
- Click the tray icon for your accounts. On KDE, drag them to reorder and right-click one to snooze
  or wake it. On other desktops each account has a small submenu for that. An account you are
  reading falls asleep 10 minutes after you leave it.
- Mute the sound from the tray menu.
- On KDE and similar Wayland desktops, popups appear at the top-left. On KDE you can pick the
  screen: put `{"toast_monitor": "DP-1"}` (your screen's name) in `~/.config/raven/settings.json`.

## Privacy and safety: what to know

- **Your sign-ins are stored on this computer, not encrypted by Raven.** Anyone who can read your
  files (including other programs you run) could use them. Use disk encryption and a screen lock.
- Raven stores no passwords. It reads one from your password manager when you ask and types it
  only into the Proton or Google sign-in page. The manager may then stay unlocked for a while,
  and other programs you run may be able to use it.
- Popups show sender, subject and sign-in codes on screen. Raven's own popups ignore
  **Do Not Disturb**. Quit Raven, or remove accounts from "Keep awake", before sharing your screen.
- A copied code may stay in your clipboard history.
- The sandbox covers each account's web page. It does not protect you from other programs on your
  computer.
- Quarantine is only a folder. Raven does not scan files for viruses.
- Raven relies on your system's WebKitGTK. Keep your system updated.

## Known limits

- Google sometimes blocks sign-in inside apps like this ("This browser or app may not be secure").
  Raven cannot fix that.
- Proton and Google can change their pages at any time. Popups, unread counts, sign-in filling and
  code copying may then stop working until Raven is updated.
- No video calls, and no sign-in methods that need the camera. Security keys and passkeys may not
  work.
- GNOME shows no tray icon without an add-on. There, and on X11 desktops, popups are normal system
  notifications.
- Work or school accounts that sign in through a company page cannot be filled.
- **The Bitwarden and Proton Pass parts are tested with stand-ins only**, not with real accounts
  or the real tools signed in. 1Password filling in this version is tested with a stand-in too.
- Raven does not ask again for items marked to need your master password before filling.
- A damaged account list is set aside as `accounts.json.bad` and Raven starts with a fresh one.
- English only.

## Where things are

| Path | What |
|---|---|
| `~/.local/share/raven/` | The app, and each account's sign-in (`accounts/`) |
| `~/.config/raven/` | Account names, order and settings |
| `~/.cache/raven/` | Temporary files, safe to delete while Raven is closed |

## Uninstall

In the Raven folder:

```
./uninstall.sh                # removes the app, keeps your sign-ins
./uninstall.sh --everything   # also deletes sign-ins and settings
```

This does not sign you out on Proton's or Google's side. To do that, end the session in your
account's security settings. Downloaded attachments are left in place.

## Similar apps

Checked December 2026. Try these too.

| App | Latest release | Notes |
|---|---|---|
| [Ferdium](https://github.com/ferdium/ferdium-app) | 7.2.3, Sep 2026 | Many web services in one app, including both. Far more features. |
| [ElectronMail](https://github.com/vladimiry/ElectronMail) | 5.3.11, Dec 2026 | Multi-account Proton client with more Proton features. No Gmail. |
| [Proton Mail desktop](https://proton.me/mail/download) | 1.17.0, Dec 2026 (Linux beta) | Proton's own app. No Gmail. |
| [Mailspring](https://github.com/Foundry376/Mailspring) | 2.0.3, Dec 2026 | A full mail program. Proton needs Proton Bridge (paid plans). |
| [Tangram](https://flathub.org/apps/re.sonny.Tangram) | 3.6, Sep 2026 | Web apps in tabs, also built on WebKitGTK. |

Raven is not the first of its kind. What it offers is narrow: a small app (a few Python files using
the system's WebKitGTK) for only Proton and Gmail, with a sandbox per account, attachment
quarantine and filling from a password manager. It has one maintainer and has had little testing.

## Tests

```
python3 -m unittest discover -s tests
```

## License

GPL-3.0-or-later (see `LICENSE`). Copyright 2026 AkiQ1776.

Included from others:

- `app/message-new-email.oga`: from KDE's Ocean sound theme, CC-BY-SA-4.0
  (`app/message-new-email.oga.license`).
- `app/raven.png`: based on the "black bird" from Google's Noto Emoji, recoloured, Apache-2.0
  (`app/raven.png.license`).

License texts for these are in `LICENSES/`.
