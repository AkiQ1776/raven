# SPDX-FileCopyrightText: 2026 AkiQ1776
# SPDX-License-Identifier: GPL-3.0-or-later
"""The tray icon and its panel on KDE, and the account list shared with the main window.

Ordinary tray menus are drawn by the desktop, which offers no dragging and no right-click on their
entries. On KDE Raven therefore draws the panel itself. Everywhere else raven.py keeps an
ordinary tray menu, where each account has a small submenu.
"""
import os

import gi
from gi.repository import Gdk, Gio, GLib, Gtk
try:
    gi.require_version('GtkLayerShell', '0.1')
    from gi.repository import GtkLayerShell
except (ImportError, ValueError):
    GtkLayerShell = None

CSS = b"""
.raven-panel { background: @theme_bg_color; color: @theme_fg_color; padding: 8px;
               border: 1px solid alpha(@theme_fg_color, 0.25); border-radius: 10px; }
.raven-panel list, .raven-panel scrolledwindow, .raven-panel viewport { background: none; }
.raven-panel row { border-radius: 6px; }
.raven-panel row:hover { background: alpha(@theme_fg_color, 0.12); }
.raven-panel .heading { font-weight: bold; }
.raven-panel .hint { font-size: smaller; opacity: 0.8; }
"""

SNI = """
<node><interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="SecondaryActivate">
    <arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
  <method name="ProvideXdgActivationToken"><arg type="s" direction="in"/></method>
  <signal name="NewTitle"/><signal name="NewIcon"/><signal name="NewToolTip"/>
</interface></node>"""
WATCHER = 'org.kde.StatusNotifierWatcher'


def panel_supported():
    return ('KDE' in os.environ.get('XDG_CURRENT_DESKTOP', '').split(':')
            and GtkLayerShell is not None and GtkLayerShell.is_supported())


def account_text(account):
    text = account.info['label']
    if account.unread > 0:
        text += f'  ({account.unread})'
    return text if account.awake else '💤 ' + text


class TrayIcon:
    """A StatusNotifierItem without a menu, so the desktop passes both clicks on to Raven."""

    def __init__(self, icon, on_click, on_middle):
        self.icon, self.title = icon, 'Raven'
        self.on_click, self.on_middle = on_click, on_middle
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.bus.register_object('/StatusNotifierItem',
                                 Gio.DBusNodeInfo.new_for_xml(SNI).interfaces[0],
                                 self.called, self.read, None)
        # Runs again when the desktop's panel restarts.
        Gio.bus_watch_name_on_connection(self.bus, WATCHER, Gio.BusNameWatcherFlags.NONE,
                                         self.register, None)

    def register(self, bus, _name, _owner):
        bus.call(WATCHER, '/StatusNotifierWatcher', WATCHER, 'RegisterStatusNotifierItem',
                 GLib.Variant('(s)', (bus.get_unique_name(),)), None, Gio.DBusCallFlags.NONE, -1,
                 None, None)

    def called(self, _bus, _sender, _path, _interface, method, _args, invocation):
        invocation.return_value(None)
        if method in ('Activate', 'ContextMenu'):
            self.on_click()
        elif method == 'SecondaryActivate':
            self.on_middle()

    def read(self, _bus, _sender, _path, _interface, name):
        return {'Category': GLib.Variant('s', 'Communications'),
                'Id': GLib.Variant('s', 'raven'),
                'Title': GLib.Variant('s', self.title),
                'Status': GLib.Variant('s', 'Active'),
                'IconName': GLib.Variant('s', self.icon),
                'ItemIsMenu': GLib.Variant('b', False),
                'ToolTip': GLib.Variant('(sa(iiay)ss)', ('', [], self.title, ''))}[name]

    def changed(self, *signals):
        for name in signals:
            self.bus.emit_signal(None, '/StatusNotifierItem', 'org.kde.StatusNotifierItem', name,
                                 None)

    def set_title(self, title):
        if title != self.title:
            self.title = title
            self.changed('NewTitle', 'NewToolTip')

    def set_icon_full(self, icon, _description):
        if icon != self.icon:
            self.icon = icon
            self.changed('NewIcon')


class AccountList(Gtk.EventBox):
    """One service's accounts: click to open, drag to reorder, right-click for options.

    Dragging is done by hand because GTK's drag-and-drop doesn't work inside popovers on Wayland.
    """

    def __init__(self, app, key, on_open, on_menu):
        super().__init__()
        self.app, self.key, self.on_open, self.on_menu = app, key, on_open, on_menu
        self.row, self.start_y, self.dragging = None, 0, False
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.add(self.list)
        self.connect('button-press-event', self.pressed)
        self.connect('motion-notify-event', self.moved)
        self.connect('button-release-event', self.released)
        self.fill()

    def fill(self):
        if self.dragging:
            return
        self.row = None
        for row in self.list.get_children():
            row.destroy()
        for account in self.app.accounts:
            if account.info['service'] != self.key:
                continue
            text = account_text(account)
            row = Gtk.ListBoxRow()
            row.account = account
            box = Gtk.Box(spacing=8, border_width=4)
            box.pack_start(Gtk.Label(label='☰'), False, False, 0)
            box.pack_start(Gtk.Label(label='✓ ' + text if account is self.app.current else text,
                                     xalign=0), True, True, 0)
            row.add(box)
            self.list.add(row)
        self.list.show_all()

    def pressed(self, _w, event):
        row = self.list.get_row_at_y(int(event.y))
        if row is None or event.button not in (1, 3):
            return False
        if event.button == 3:
            self.on_menu(row, event)
        else:
            self.row, self.start_y, self.dragging = row, event.y, False
        return True

    def moved(self, _w, event):
        if self.row is None:
            return False
        if not self.dragging and abs(event.y - self.start_y) > 6:
            self.dragging = True
            self.row.set_opacity(0.5)
        if self.dragging:
            self.list.drag_unhighlight_row()
            over = self.list.get_row_at_y(int(event.y))
            if over is not None and over is not self.row:
                self.list.drag_highlight_row(over)
        return True

    def released(self, _w, event):
        row, self.row = self.row, None
        if row is None or event.button != 1:
            return False
        self.list.drag_unhighlight_row()
        if not self.dragging:
            self.on_open(row.account)
            return True
        self.dragging = False
        row.set_opacity(1)
        rows = self.list.get_children()
        over = self.list.get_row_at_y(int(event.y))
        if over is None:  # dropped above the first or below the last row
            over = rows[0] if event.y < 0 else rows[-1]
        if over is not row:
            self.app.move_account(row.account, rows.index(over))
            self.fill()
        return True


class TrayPanel:
    """The panel, on a clear sheet over each screen that closes it when clicked beside it.

    The desktop's idea of where the icon is goes wrong when screens are scaled differently, so the
    panel opens on whichever sheet the pointer turns out to be on, right at the pointer.
    """

    def __init__(self, app, services, actions):
        self.app, self.services, self.actions = app, services, actions
        self.sheets, self.lists, self.box, self.timer = [], [], None, 0
        self.styled = False

    def toggle(self):
        if self.sheets:
            self.close()
        else:
            self.open()

    def open(self):
        if not self.styled:
            style = Gtk.CssProvider()
            style.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.styled = True
        display = Gdk.Display.get_default()
        for n in range(display.get_n_monitors()):
            self.sheets.append(self.sheet(display.get_monitor(n)))
        self.timer = GLib.timeout_add(400, self.no_pointer)

    def sheet(self, monitor):
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL, app_paintable=True, decorated=False)
        win.set_visual(win.get_screen().get_rgba_visual() or win.get_visual())
        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_namespace(win, 'raven-panel')
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_monitor(win, monitor)
        GtkLayerShell.set_exclusive_zone(win, -1)
        GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.ON_DEMAND)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT,
                     GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(win, edge, True)
        win.area = monitor.get_geometry()
        win.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.POINTER_MOTION_MASK
                       | Gdk.EventMask.BUTTON_PRESS_MASK)
        win.connect('enter-notify-event', lambda w, e: self.place(w, e.x, e.y))
        win.connect('motion-notify-event', lambda w, e: self.place(w, e.x, e.y))
        win.connect('button-press-event', lambda *_: self.close() or True)
        win.connect('key-press-event',
                    lambda _w, e: e.keyval == Gdk.KEY_Escape and (self.close() or True))
        win.show()
        return win

    def no_pointer(self):
        """Opened without a pointer, for example from the keyboard."""
        self.timer = 0
        if self.sheets and self.box is None:
            sheet = self.sheets[0]
            self.place(sheet, sheet.area.width, sheet.area.height)
        return False

    def close(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        sheets, self.sheets, self.lists, self.box = self.sheets, [], [], None
        for win in sheets:
            win.destroy()

    def refresh(self):
        for accounts in self.lists:
            accounts.fill()

    def place(self, sheet, x, y):
        if self.box is not None or sheet not in self.sheets:
            return False
        self.box = self.build(sheet.area.height - 160)
        catcher = Gtk.EventBox(halign=Gtk.Align.START, valign=Gtk.Align.START)
        catcher.connect('button-press-event', lambda *_: True)  # a click inside is not beside it
        catcher.add(self.box)
        catcher.show_all()
        size = catcher.get_preferred_size()[1]
        gap, clear = 8, 34  # clear: enough to stay off the taskbar
        left = min(max(gap, x - size.width / 2), sheet.area.width - size.width - gap)
        top = y - size.height - clear if y > sheet.area.height / 2 else y + clear
        top = min(max(gap, top), sheet.area.height - size.height - gap)
        catcher.set_margin_start(max(0, int(left)))
        catcher.set_margin_top(max(0, int(top)))
        sheet.add(catcher)
        return False

    def build(self, room):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.get_style_context().add_class('raven-panel')
        box.set_size_request(320, -1)
        box.add(self.button('Open Raven', self.app.show_window))
        accounts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for key, service in self.services.items():
            if not any(a.info['service'] == key for a in self.app.accounts):
                continue
            heading = Gtk.Label(label=service['name'], xalign=0, margin_top=6, margin_start=4)
            heading.get_style_context().add_class('heading')
            accounts.add(heading)
            rows = AccountList(self.app, key, self.open_account, self.options)
            self.lists.append(rows)
            accounts.add(rows)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    propagate_natural_height=True,
                                    max_content_height=max(150, room - 34 * len(self.actions)))
        scroll.add(accounts)
        box.add(scroll)
        hint = Gtk.Label(label='Drag to move. Right-click to snooze or wake.', xalign=0,
                         margin_start=4, margin_bottom=4)
        hint.get_style_context().add_class('hint')
        box.add(hint)
        box.add(Gtk.Separator())
        mute = Gtk.CheckButton(label='Mute sound', active=bool(self.app.settings.get('muted')),
                               margin=6)
        mute.connect('toggled', lambda b: self.app.set_muted(b.get_active()))
        box.add(mute)
        for words, action in self.actions:
            box.add(self.button(words, action))
        return box

    def button(self, words, action):
        button = Gtk.ModelButton(text=words)
        button.connect('clicked', lambda *_: (self.close(), action()))
        return button

    def open_account(self, account):
        self.close()
        self.app.show_window(account)

    def options(self, row, _event):
        account = row.account
        same = [a for a in self.app.accounts if a.info['service'] == account.info['service']]
        at = same.index(account)
        pop = Gtk.Popover(relative_to=row, position=Gtk.PositionType.BOTTOM)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, border_width=6)

        def add(words, action, usable=True):
            button = Gtk.ModelButton(text=words, sensitive=usable)
            # The row goes away when the list is drawn again, so let the popover finish first.
            button.connect('clicked', lambda *_: (pop.popdown(), GLib.idle_add(
                lambda: (action(), self.refresh()) and False)))
            box.add(button)
        if account.awake:
            add('💤 Snooze', lambda: self.app.snooze(account))
        else:
            add('Wake up', lambda: self.app.toggle_awake(account, True))
        add('Move up', lambda: self.app.move_account(account, at - 1), at > 0)
        add('Move down', lambda: self.app.move_account(account, at + 1), at < len(same) - 1)
        pop.add(box)
        pop.show_all()
        pop.popup()
        self.popover = pop
