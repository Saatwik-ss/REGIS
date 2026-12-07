"""REGIS panel and app launcher for Wayland sessions."""

from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Libxfce4windowing", "0.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, GtkLayerShell, Libxfce4windowing, Pango
from settings import Settings, Wallpaper

DESKTOP = Path(__file__).resolve().parent
APP_ID = "org.regis.Shell"
SUPPORTS_SVG = any(fmt.get_name() == "svg" for fmt in GdkPixbuf.Pixbuf.get_formats())


def button(icon, text, tooltip, callback):
    widget = Gtk.Button()
    box = Gtk.Box(spacing=8)
    if SUPPORTS_SVG and Gtk.IconTheme.get_default().has_icon(icon):
        box.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR), False, False, 0)
    elif not text:
        text = tooltip.split("  ·  ")[0]
    if text:
        box.pack_start(Gtk.Label(label=text), False, False, 0)
    widget.add(box)
    widget.set_tooltip_text(tooltip)
    widget.get_accessible().set_name(tooltip)
    widget.connect("clicked", lambda _: callback())
    return widget


class Launcher(Gtk.ApplicationWindow):
    def __init__(self, shell):
        super().__init__(application=shell, title="Applications")
        self.shell = shell
        self.set_default_size(490, 450)
        self.set_name("launcher")
        self.set_position(Gtk.WindowPosition.CENTER)
        self.connect("key-press-event", self.on_key)
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=20)
        self.add(layout)
        self.search = Gtk.SearchEntry(placeholder_text="Search applications")
        self.search.connect("changed", self.filter_apps)
        self.search.connect("activate", self.launch_selected)
        layout.pack_start(self.search, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        layout.pack_start(scroll, True, True, 0)
        self.apps = Gtk.ListBox()
        self.apps.set_placeholder(Gtk.Label(label="No matching applications"))
        self.apps.connect("row-activated", self.launch)
        scroll.add(self.apps)
        installed = (app for app in Gio.AppInfo.get_all() if app.should_show())
        for app in sorted(installed, key=lambda app: app.get_display_name().casefold()):
            row = Gtk.ListBoxRow()
            row.app = app
            row.keywords = f"{app.get_display_name()} {app.get_executable()} {app.get_id()}".casefold()
            content = Gtk.Box(spacing=14, margin=10)
            icon = app.get_icon() or Gio.ThemedIcon.new("application-x-executable")
            content.add(Gtk.Image.new_from_gicon(icon, Gtk.IconSize.DND))
            label = Gtk.Label(label=app.get_display_name(), xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            content.add(label)
            row.add(content)
            self.apps.add(row)

        hints = Gtk.Label(label="Super + 1–4   Workspaces      •      Alt + Tab   Switch apps")
        hints.get_style_context().add_class("muted")
        layout.pack_end(hints, False, False, 0)
        self.apps.set_filter_func(lambda row: self.search.get_text().casefold() in row.keywords)
        self.show_all()
        self.filter_apps()
        self.search.grab_focus()

    def filter_apps(self, *_):
        self.apps.invalidate_filter()
        first = next((row for row in self.apps if row.get_child_visible()), None)
        self.apps.select_row(first)

    def on_key(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        if event.keyval == Gdk.KEY_Down and self.search.has_focus():
            selected = self.apps.get_selected_row()
            if selected:
                selected.grab_focus()
                return True
        return False

    def launch_selected(self, *_):
        selected = self.apps.get_selected_row()
        if selected:
            self.launch(self.apps, selected)

    def launch(self, _, row):
        try:
            context = Gdk.Display.get_default().get_app_launch_context()
            row.app.launch([], context)
        except GLib.Error as error:
            self.shell.report(error)
            return
        self.destroy()


class Shell(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.panel = None
        self.tasks = {}
        self.ready = Gio.SimpleAction.new_stateful("ready", None, GLib.Variant("b", False))
        self.ready.set_enabled(False)
        self.add_action(self.ready)
        commands = {
            "launcher": lambda: self.present_window(Launcher),
            "assistant": lambda: self.run_module("regis.assistant"),
            "review": lambda: self.run_module("regis.assistant", "--changes"),
            "settings": lambda: self.present_window(Settings),
            "lock": self.lock,
            "logout": self.logout,
            "next": lambda: self.cycle(1),
            "previous": lambda: self.cycle(-1),
        }
        for name, command in commands.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _, value, fn=command: fn())
            self.add_action(action)

    def do_activate(self):
        if self.panel:
            return
        provider = Gtk.CssProvider()
        provider.load_from_path(str(DESKTOP / "shell.css"))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.screen = Libxfce4windowing.Screen.get_default()
        backdrop = self.layer("backdrop", GtkLayerShell.Layer.BACKGROUND)
        self.wallpaper = Wallpaper(backdrop)
        try:
            self.wallpaper.restore()
        except (OSError, GLib.Error, ValueError) as error:
            self.report(error)
        GtkLayerShell.set_anchor(backdrop, GtkLayerShell.Edge.BOTTOM, True)
        GtkLayerShell.set_exclusive_zone(backdrop, -1)
        backdrop.show()
        self.panel = self.layer("panel", GtkLayerShell.Layer.TOP)
        GtkLayerShell.auto_exclusive_zone_enable(self.panel)
        bar = Gtk.Box(spacing=4, margin=6)
        self.panel.add(bar)
        launcher = button("view-app-grid-symbolic", "REGIS", "Applications  ·  Super+D",
                          lambda: self.present_window(Launcher))
        launcher.set_name("brand")
        bar.add(launcher)
        bar.add(button("folder-symbolic", "", "Files  ·  Super+O", lambda: self.spawn("thunar")))
        bar.add(button("utilities-terminal-symbolic", "", "Terminal  ·  Super+Enter", lambda: self.spawn("foot")))
        bar.add(button("document-edit-symbolic", "", "Text editor  ·  Super+E", lambda: self.spawn("mousepad")))
        bar.add(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.taskbar = Gtk.Box(spacing=4)
        scroll.add(self.taskbar)
        bar.pack_start(scroll, True, True, 0)
        assistant = button("starred-symbolic", "Assistant", "Assistant  ·  Super+A",
                           lambda: self.activate_action("assistant", None))
        assistant.set_name("assistant")
        bar.pack_start(assistant, False, False, 0)
        review = button("view-list-symbolic", "Review", "Review actions  ·  Super+R",
                        lambda: self.activate_action("review", None))
        review.set_name("review")
        bar.pack_start(review, False, False, 0)
        self.clock = Gtk.Label()
        self.clock.set_name("clock")
        self.tick()
        bar.pack_start(self.clock, False, False, 0)
        bar.add(button("preferences-system-symbolic", "", "Settings  ·  Super+I",
                       lambda: self.present_window(Settings)))
        bar.add(button("system-shutdown-symbolic", "", "Power  ·  Super+Shift+E", self.logout))
        self.screen.connect("window-opened", self.add_task)
        self.screen.connect("window-closed", self.remove_task)
        self.screen.connect("active-window-changed", self.highlight)
        for task in self.screen.get_windows():
            self.add_task(self.screen, task)
        self.panel.connect("map", self.on_map)
        self.panel.show_all()

    def layer(self, name, level):
        window = Gtk.ApplicationWindow(application=self)
        window.set_name(name)
        GtkLayerShell.init_for_window(window)
        GtkLayerShell.set_namespace(window, "regis-" + name)
        GtkLayerShell.set_layer(window, level)
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(window, edge, True)
        return window

    def on_map(self, panel):
        if self.ready.get_state().get_boolean():
            return
        self.ready.set_state(GLib.Variant("b", True))
        if Path("/dev/virtio-ports/org.regis.ready").exists():
            self.run_module("updates.guest")

    def tick(self):
        now = datetime.now()
        self.clock.set_text(now.strftime("%a %d %b   %H:%M"))
        self.clock.set_tooltip_text(now.strftime("%A, %d %B %Y"))
        GLib.timeout_add_seconds(60 - now.second, self.tick)
        return False

    def add_task(self, screen, task):
        if task in self.tasks or task.is_skip_tasklist():
            return
        item = Gtk.Button()
        title = Gtk.Label()
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(18)
        item.add(title)
        item.connect("clicked", lambda _: self.focus(task))

        def rename(*_):
            name = task.get_name() or "Untitled window"
            title.set_text(name)
            item.set_tooltip_text(name)

        handler = task.connect("name-changed", rename)
        self.tasks[task] = (item, handler)
        rename()
        self.taskbar.add(item)
        item.show_all()
        self.highlight()

    def remove_task(self, screen, task):
        if task in self.tasks:
            item, handler = self.tasks.pop(task)
            task.disconnect(handler)
            item.destroy()

    def highlight(self, *_):
        active = self.screen.get_active_window()
        for task, (item, _) in self.tasks.items():
            item.set_name("active" if task == active else "task")

    def focus(self, task):
        seats = self.screen.get_seats()
        if seats:
            try:
                task.activate(seats[0], Gtk.get_current_event_time())
            except GLib.Error as error:
                self.report(error)

    def cycle(self, direction):
        tasks = list(self.tasks)
        if tasks:
            active = self.screen.get_active_window()
            index = tasks.index(active) if active in tasks else -1
            self.focus(tasks[(index + direction) % len(tasks)])

    def present_window(self, view):
        for window in self.get_windows():
            if isinstance(window, view):
                window.present()
                return
        view(self)

    def report(self, error):
        message = Gio.Notification.new("REGIS could not complete the request")
        message.set_body(str(error))
        self.send_notification("error", message)

    def run_module(self, module, *args):
        env = {**os.environ, "PYTHONPATH": str(DESKTOP.parent)}
        self.spawn(sys.executable, "-P", "-m", module, *args, env=env)

    def spawn(self, *args, env=None):
        try:
            launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
            if env:
                launcher.set_environ([f"{k}={v}" for k, v in env.items()])
            process = launcher.spawnv(args)
            process.wait_check_async(None, self.check_exit)
        except GLib.Error as error:
            self.report(error)

    def check_exit(self, process, result):
        try:
            process.wait_check_finish(result)
        except GLib.Error as error:
            self.report(error)

    def lock(self):
        if not shutil.which("swaylock"):
            self.report("Install swaylock to lock the screen.")
            return
        try:
            status = subprocess.run(["passwd", "-S"], capture_output=True, text=True, timeout=2)
        except (OSError, subprocess.TimeoutExpired) as error:
            self.report(error)
            return
        if status.returncode or status.stdout.split()[1:2] != ["P"]:
            self.report("Set an account password before locking this session.")
            return
        self.spawn("swaylock", "--color", "111921", "--indicator", "--show-failed-attempts")

    def logout(self):
        dialog = Gtk.MessageDialog(application=self, title="Power", text="End this session?")
        dialog.format_secondary_text("Save your work first. Restart and Shut down affect the whole computer.")
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Lock", 4,
                           "Sign out", 1, "Restart", 2, "Shut down", 3)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        if response == 4:
            self.lock()
        elif response == 1:
            if os.environ["REGIS_COMPOSITOR"] == "sway":
                self.spawn("swaymsg", "exit")
            else:
                self.spawn("labwc", "--exit")
        elif response in (2, 3):
            action = "reboot" if response == 2 else "poweroff"
            try:
                result = subprocess.run(["systemctl", "--no-ask-password", action],
                                        capture_output=True, text=True, timeout=5)
                if result.returncode:
                    self.report(result.stderr.strip())
            except (OSError, subprocess.TimeoutExpired) as error:
                self.report(error)


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    if not GtkLayerShell.is_supported():
        sys.exit("REGIS requires a Wayland session with layer shell support.")
    sys.exit(Shell().run())
