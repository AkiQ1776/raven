#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
# Raven installer: copies the app into your home folder and adds it to the app menu.
# Safe to run again to update; your accounts and logins are kept.
#   --autostart   start hidden in the tray when you log in
#   --yes         install missing packages without asking
#   --skip-deps   do not check packages (other distributions)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
DEST="$DATA_HOME/raven"

autostart=0 yes=0 skip_deps=0
for arg in "$@"; do
  case "$arg" in
    --autostart) autostart=1 ;;
    --yes) yes=1 ;;
    --skip-deps) skip_deps=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done
if ((EUID == 0)); then
  echo "Run this as your normal user, not with sudo. It asks before installing packages." >&2
  exit 1
fi

family() {
  local ID="" ID_LIKE=""
  # shellcheck disable=SC1090
  . "${RAVEN_OS_RELEASE:-/etc/os-release}" 2>/dev/null || true
  case " $ID $ID_LIKE " in
    *" arch "*) echo arch ;;
    *" debian "* | *" ubuntu "*) echo debian ;;
    *" fedora "*) echo fedora ;;
    *) echo unknown ;;
  esac
}

installed() {
  case "$FAMILY" in
    arch) pacman -T "$1" >/dev/null 2>&1 ;;
    debian) [[ "$(dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null)" == ii* ]] ;;
    fedora) rpm -q --whatprovides "$1" >/dev/null 2>&1 ;;
  esac
}

if ((!skip_deps)); then
  FAMILY="$(family)"
  case "$FAMILY" in
    arch)
      DEPS=(python-gobject gtk3 webkit2gtk-4.1 libayatana-appindicator libnotify gtk-layer-shell
            imagemagick pipewire-audio bubblewrap xdg-dbus-proxy wl-clipboard)
      INSTALL=(pacman -S --needed) ;;
    debian)
      DEPS=(python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-ayatanaappindicator3-0.1
            gir1.2-notify-0.7 gir1.2-gtklayershell-0.1 imagemagick pipewire-bin bubblewrap
            xdg-dbus-proxy wl-clipboard)
      INSTALL=(apt-get install) ;;
    fedora)
      DEPS=(python3-gobject gtk3 webkit2gtk4.1 libayatana-appindicator-gtk3 libnotify gtk-layer-shell
            ImageMagick pipewire-utils bubblewrap xdg-dbus-proxy wl-clipboard)
      INSTALL=(dnf install) ;;
    *)
      echo "This installer knows Arch, Debian/Ubuntu and Fedora (and systems based on them)."
      echo "Install Python GObject, GTK 3, WebKitGTK 4.1, Ayatana AppIndicator, libnotify and"
      echo "bubblewrap yourself, then run: ./install.sh --skip-deps"
      exit 1 ;;
  esac

  missing=()
  for p in "${DEPS[@]}"; do installed "$p" || missing+=("$p"); done
  if ((${#missing[@]})); then
    echo "Raven needs these packages, which are not installed:"
    echo "  ${missing[*]}"
    echo "Command: sudo ${INSTALL[*]} ${missing[*]}"
    if ((!yes)); then
      if [[ ! -t 0 ]]; then
        echo "Nothing was installed. Run that command yourself, then run this installer again."
        exit 1
      fi
      read -r -p "Run it now? [y/N] " answer
      if [[ ! "$answer" =~ ^[Yy] ]]; then
        echo "Nothing was installed."
        exit 1
      fi
    fi
    ((yes)) && INSTALL+=("$([[ $FAMILY == arch ]] && echo --noconfirm || echo -y)")
    if ! sudo "${INSTALL[@]}" "${missing[@]}"; then
      echo "Package install failed. Update your system's package list, then try again." >&2
      exit 1
    fi
  fi
fi
has_manager=0
for tool in op bw rbw pass-cli; do
  if command -v "$tool" >/dev/null || [[ -x "$HOME/.local/bin/$tool" || -x "$HOME/.cargo/bin/$tool" ]]; then
    has_manager=1
  fi
done
((has_manager)) || cat <<'EOF'
Note: no password manager tool found. The fill and 'log in to all' buttons need one of:
  1Password (op):            https://www.1password.dev/cli/get-started
  Bitwarden (bw or rbw):     https://bitwarden.com/help/cli/  or  https://github.com/doy/rbw
  Proton Pass (pass-cli):    https://github.com/protonpass/pass-cli
Raven does not install them.
EOF

running="^/usr/bin/python3 ($DEST/raven\.py|$HOME/\.local/bin/raven)"
if pgrep -f "$running" >/dev/null; then
  echo "Closing the running Raven to update it."
  pkill -f "$running" || true
fi

mkdir -p "$DEST" "$HOME/.local/bin" "$DATA_HOME/applications"
cp "$HERE"/app/*.* "$DEST/"
chmod +x "$DEST/raven.py"
ln -sf "$DEST/raven.py" "$HOME/.local/bin/raven"

cat > "$DATA_HOME/applications/raven.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Raven
GenericName=Mail
Comment=Proton Mail and Gmail accounts, each kept apart
Exec="$DEST/raven.py"
Icon=$DEST/raven.png
Categories=Network;Email;
StartupWMClass=raven.py
Terminal=false
EOF
update-desktop-database "$DATA_HOME/applications" 2>/dev/null || true

if ((autostart)); then
  mkdir -p "$CONFIG_HOME/autostart"
  sed "s|^Exec=.*|Exec=env RAVEN_HIDDEN=1 \"$DEST/raven.py\"|" \
    "$DATA_HOME/applications/raven.desktop" > "$CONFIG_HOME/autostart/raven.desktop"
  echo "Raven will start when you log in."
fi

echo "Raven installed. Open it from the app menu, or run: ~/.local/bin/raven"
