# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""Raven's notifications.

Where the desktop supports the Wayland layer-shell (KDE, Sway, Hyprland...), Raven draws its own
popups at the top-left of the screen; they ignore Do Not Disturb. Everywhere else (GNOME, X11)
it sends ordinary system notifications.
"""
import re
import subprocess

import gi
from gi.repository import Gdk, GLib, Gtk, Pango
try:
    gi.require_version('GtkLayerShell', '0.1')
    from gi.repository import GtkLayerShell
except (ImportError, ValueError):
    GtkLayerShell = None
gi.require_version('Notify', '0.7')
from gi.repository import Notify  # noqa: E402

TIMEOUT_S = 15       # normal toast
CODE_TIMEOUT_S = 60  # toast with a code to copy
MAX_SHOWN = 4
GAP = 10
MARGIN = 16

CSS = b"""
.raven-toast { background: rgba(32, 30, 28, 0.94); border-radius: 12px;
              border: 1px solid rgba(255, 255, 255, 0.08); padding: 12px 14px; }
.raven-toast .title { color: #f2e6d8; font-weight: bold; }
.raven-toast .body { color: #cfc3b5; }
.raven-toast .account { color: #b59a7c; font-size: smaller; }
"""


def connector_monitor(connector):
    """GDK monitor for a connector name like 'DP-1' (KDE only, via kscreen-doctor).

    With no name, None: the desktop picks the screen.
    """
    if not connector:
        return None
    display = Gdk.Display.get_default()
    try:
        out = subprocess.run(['kscreen-doctor', '-o'], capture_output=True, text=True,
                             timeout=5).stdout
        out = re.sub(r'\x1b\[[0-9;]*m', '', out)
        block = out.split(f' {connector} ', 1)[1].split('Output:', 1)[0]
        x, y = map(int, re.search(r'Geometry: (-?\d+),(-?\d+)', block).groups())
        for i in range(display.get_n_monitors()):
            g = display.get_monitor(i).get_geometry()
            if (g.x, g.y) == (x, y):
                return display.get_monitor(i)
    except (OSError, IndexError, AttributeError, subprocess.SubprocessError):
        pass
    return display.get_primary_monitor() or display.get_monitor(0)


def copy_text(text):
    """Clipboard copy that works from an unfocused popup on Wayland."""
    try:
        subprocess.run(['wl-copy'], input=text, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)


class Toaster:
    def __init__(self, connector=''):
        self.connector = connector
        self.monitor = None
        self.shown = []
        self.styled = False
        self.notes = []  # system notifications, kept so their buttons keep working

    def _setup(self):
        # Done on first toast, when the display surely exists (not at import/startup).
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gdk.Display.get_default().connect('monitor-added', lambda *_: self._reset())
        Gdk.Display.get_default().connect('monitor-removed', lambda *_: self._reset())
        self.styled = True

    def _reset(self):
        self.monitor = None

    def system_note(self, title, body, account_label, on_click, icon, code):
        heading = f'{account_label}: {title}' if account_label else title
        note = Notify.Notification.new(heading, GLib.markup_escape_text(body or ''),
                                       str(icon) if icon else None)
        if on_click:
            note.add_action('default', 'Open', lambda *_: on_click())
        if code:
            note.add_action('copy', f'Copy {code}', lambda *_: copy_text(code))
        self.notes = self.notes[-19:] + [note]
        try:
            note.show()
        except GLib.Error:
            print('raven: no notification service', flush=True)

    def show(self, title, body, account_label=None, on_click=None, icon=None, code=None):
        if GtkLayerShell is None or not GtkLayerShell.is_supported():
            self.system_note(title, body, account_label, on_click, icon, code)
            return
        if not self.styled:
            self._setup()
        if self.monitor is None:
            self.monitor = connector_monitor(self.connector)
        while len(self.shown) >= MAX_SHOWN:
            self._close(self.shown[0])
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_decorated(False)
        win.set_app_paintable(True)
        visual = win.get_screen().get_rgba_visual()
        if visual is not None:
            win.set_visual(visual)
        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_namespace(win, 'raven-toast')
        GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)
        if self.monitor is not None:
            GtkLayerShell.set_monitor(win, self.monitor)
        GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.LEFT, True)
        GtkLayerShell.set_margin(win, GtkLayerShell.Edge.LEFT, MARGIN)

        box = Gtk.Box(spacing=12)
        box.get_style_context().add_class('raven-toast')
        box.set_size_request(340, -1)
        if icon:
            try:
                from gi.repository import GdkPixbuf
                pix = GdkPixbuf.Pixbuf.new_from_file_at_size(str(icon), 36, 36)
                box.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 0)
            except GLib.Error:
                pass
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for cls, s in (('account', account_label), ('title', title), ('body', body)):
            if not s:
                continue
            lbl = Gtk.Label(label=s, xalign=0)
            lbl.set_line_wrap(True)
            lbl.set_max_width_chars(42)
            lbl.set_lines(2 if cls == 'body' else 1)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.get_style_context().add_class(cls)
            text.pack_start(lbl, False, False, 0)
        box.pack_start(text, True, True, 0)
        if code:
            btn = Gtk.Button(label=f'Copy {code}')
            btn.set_valign(Gtk.Align.CENTER)
            btn.set_tooltip_text('Copy the code')

            def copy(b):
                copy_text(code)
                b.set_label('Copied ✓')
                GLib.timeout_add_seconds(2, lambda: self._close(win) or False)
            btn.connect('clicked', copy)
            box.pack_start(btn, False, False, 0)
        ev = Gtk.EventBox()
        ev.add(box)
        ev.connect('button-press-event', lambda *_: (on_click and on_click(), self._close(win)))
        win.add(ev)
        win.on_click = on_click
        # Hovering keeps the toast open; it closes a few seconds after the pointer leaves.
        ev.connect('enter-notify-event', lambda *_: self._stop_timer(win))
        ev.connect('leave-notify-event', lambda *_: self._start_timer(win, 4))
        win.timer = 0
        self._start_timer(win, CODE_TIMEOUT_S if code else TIMEOUT_S)
        self.shown.append(win)
        win.show_all()
        self._restack()

    def _stop_timer(self, win):
        if win.timer:
            GLib.source_remove(win.timer)
            win.timer = 0

    def _start_timer(self, win, seconds):
        self._stop_timer(win)
        win.timer = GLib.timeout_add_seconds(seconds, lambda: self._close(win) or False)

    def _close(self, win):
        if win not in self.shown:
            return
        self.shown.remove(win)
        if win.timer:
            GLib.source_remove(win.timer)
            win.timer = 0
        win.destroy()
        self._restack()

    def _restack(self):
        top = MARGIN
        for win in self.shown:  # oldest at the top, newer ones below
            GtkLayerShell.set_margin(win, GtkLayerShell.Edge.TOP, top)
            top += max(win.get_allocated_height(), win.get_preferred_height()[1]) + GAP
