#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
# Removes Raven. Add --everything to also delete saved logins and settings.
set -uo pipefail
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"
DEST="$DATA_HOME/raven"
pkill -f "^/usr/bin/python3 ($DEST/raven\.py|$HOME/\.local/bin/raven)" 2>/dev/null
rm -f "$HOME/.local/bin/raven" "$DATA_HOME/applications/raven.desktop" \
      "$CONFIG_HOME/autostart/raven.desktop"
if [[ "${1:-}" == "--everything" ]]; then
  rm -rf "$DEST" "$CONFIG_HOME/raven" "$CACHE_HOME/raven"
  echo "Raven and all its logins removed. Attachments in ~/Downloads/Raven Quarantine were left alone."
else
  find "$DEST" -maxdepth 1 -type f -delete 2>/dev/null; rm -rf "$DEST/__pycache__"
  echo "Raven removed. Logins kept in $DEST/accounts (use --everything to delete them)."
fi
