# Raven

Proton Mail and Gmail accounts in one Linux window, each with its own login and sandbox.

![Raven with the Fill in menu open](docs/fill-in.png)

It shows the normal Proton and Google web pages. Early release: I use it every day on KDE (Arch-based), other desktops and distros are untested.

Not affiliated with Proton, Google, 1Password or Bitwarden.

## Features

- Switch between accounts from two lists, with mail and calendar for each
- Popups, a sound and an unread count in the tray, with a copy button for sign-in codes
- Accounts you rarely use can sleep, so they use no memory until you open them
- Fills logins from 1Password, Bitwarden, Vaultwarden or Proton Pass
- Attachments go to a folder and are never opened for you
- Links open in your normal browser
- Camera, microphone and location requests are refused

| First start | Tray (KDE) |
|---|---|
| ![Password manager choice](docs/first-page.png) | ![Tray panel](docs/tray.png) |

Custom domains work if Proton or Google hosts the mail. Other mail servers aren't supported yet.

## Install

Works on Arch, Debian 12+, Ubuntu 24.04+, Fedora and anything based on those.

```sh
git clone https://github.com/AkiQ1776/raven.git
cd raven
./install.sh
```

The installer shows which packages are missing and asks before installing them. Use `./install.sh --autostart` to start Raven in the tray at login. To update, `git pull` and run it again.

To remove it, run `./uninstall.sh`. Add `--everything` to delete your logins and settings too.

## Password managers

Optional. Raven uses the manager's command-line tool, which you install yourself. Logins need the web address saved with them (`https://account.proton.me` or `https://accounts.google.com`) or they won't show up.

**1Password:** install the [CLI](https://www.1password.dev/cli/get-started) and turn on Settings → Developer → Integrate with 1Password CLI.

**Bitwarden / Vaultwarden:** install [`bw`](https://bitwarden.com/help/cli/), then pick Bitwarden in Raven and sign in. This login is separate from any `bw login` you did yourself. Raven keeps the session key in memory and locks after 15 idle minutes (`bw_lock_minutes` in the settings file). Unlocking in Raven ends a session you have open in a terminal. 2FA codes need Bitwarden Premium.

**Bitwarden with [`rbw`](https://github.com/doy/rbw)** (1.15.0 or newer): set it up with `rbw config set email you@example.com` and `rbw login`. It asks for your password in its own window.

**Proton Pass:** needs a paid Proton Pass plan, since Proton doesn't allow the [CLI](https://github.com/protonpass/pass-cli) on free ones. Raven has to list all logins in your vaults to find the web addresses, passwords included. It drops the passwords right away, but Proton counts them as read.

1Password is the only one I've used with real accounts. Bitwarden and paid Proton Pass were only tested against fake versions of their tools, so expect bugs there.

## Usage

- **Proton Mail ▾** and **Gmail ▾** list your accounts. Drag to reorder, right-click for options.
- **Fill in ▾** fills the current login page. Ctrl+Shift+L uses the last manager again.
- **Sign in to all ▾** signs in every account that is logged out.
- **+** adds an account, or one for every saved login.
- **⋮** has rename, keep awake, remove, password manager and quit.

Closing the window keeps Raven in the tray. Ctrl+Q quits.

Accounts that are awake use a few hundred MB each. Sleeping ones (💤) don't notify you. An account you opened goes back to sleep 10 minutes after you leave it.

On KDE you can choose the screen for popups with `{"toast_monitor": "DP-1"}` in `~/.config/raven/settings.json`.

## Security

- Raven doesn't encrypt your logins on disk. Anyone who can read your files could use them, so use disk encryption and a screen lock.
- Passwords are never stored. They're read when you ask and only typed into the Proton or Google login page. Your password manager may stay unlocked for a while afterwards.
- Popups show sender, subject and codes, and ignore Do Not Disturb. Keep that in mind before you share your screen.
- Copied codes can stay in your clipboard history.
- Attachments aren't scanned for viruses.

## Known issues

- Google sometimes refuses to sign in with "This browser or app may not be secure"
- Changes to the Proton or Google pages can break popups, unread counts and filling until Raven is updated
- No video calls, and passkeys and security keys may not work
- GNOME needs an extension for the tray icon
- Company logins (SSO) can't be filled
- English only

## Files

- `~/.local/share/raven/`: the app and your logins
- `~/.config/raven/`: account names, order and settings
- `~/.cache/raven/`: temporary files

## Alternatives

[ElectronMail](https://github.com/vladimiry/ElectronMail) has more Proton features but no Gmail. [Ferdium](https://github.com/ferdium/ferdium-app) does lots of services.

## Contributing

If you use Bitwarden, Vaultwarden or paid Proton Pass, [let me know](https://github.com/AkiQ1776/raven/issues) how it goes, even if it just worked. Code changes: see [CONTRIBUTING.md](CONTRIBUTING.md). Never post passwords, codes or your real addresses.

## License

GPL-3.0-or-later. The mail sound is from KDE's Ocean theme (CC-BY-SA-4.0) and the icon is a recoloured Noto Emoji bird (Apache-2.0). Both licenses are in `LICENSES/`.
