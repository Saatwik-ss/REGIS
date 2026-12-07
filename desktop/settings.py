"""Native desktop settings. Device actions run as the signed-in user."""

from pathlib import Path
import shutil

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango


class Wallpaper:
    def __init__(self, window):
        self.context = window.get_style_context()
        self.preference = Path(GLib.get_user_config_dir()) / "regis" / "wallpaper"
        self.provider = None
        self.path = None

    def set(self, path, save=True):
        provider = None
        if path:
            if not path.is_absolute() or not path.is_file():
                raise ValueError("Choose an image stored on this computer.")
            fmt, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
            if not fmt or fmt.get_name() not in ("jpeg", "png") or width * height > 30_000_000:
                raise ValueError("Choose a PNG or JPEG image up to 30 megapixels.")
            provider = Gtk.CssProvider()
            provider.load_from_data(
                ('#backdrop { background: center / cover no-repeat url("' + path.as_uri() + '"); }').encode()
            )
        if save:
            if path:
                self.preference.parent.mkdir(parents=True, exist_ok=True)
                GLib.file_set_contents(str(self.preference), str(path).encode())
            else:
                self.preference.unlink(missing_ok=True)
        if self.provider:
            self.context.remove_provider(self.provider)
        if provider:
            self.context.add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self.provider, self.path = provider, path

    def restore(self):
        if self.preference.is_file():
            self.set(Path(self.preference.read_text(encoding="utf-8")), save=False)


class Settings(Gtk.ApplicationWindow):
    def __init__(self, shell):
        super().__init__(application=shell, title="Settings")
        self.shell = shell
        self.set_name("settings")
        self.set_default_size(570, 490)
        self.connect("key-press-event", self.on_key)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.add(scroll)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=20)
        scroll.add(self.rows)

        self.audio = {}
        for label, node, tab in [
            ("Speakers", "@DEFAULT_AUDIO_SINK@", "3"),
            ("Microphone", "@DEFAULT_AUDIO_SOURCE@", "4"),
        ]:
            row, status = self.row(label)
            mute = self.control(row, "Mute", lambda name=node: self.toggle_audio(name))
            mute.set_sensitive(False)
            mute.get_accessible().set_name("Toggle mute for " + label.lower())
            self.audio[node] = (status, mute)
            self.tool(row, "Mixer", "pavucontrol", "--tab", tab)

        row, self.network = self.row("Network")
        connect = self.tool(row, "Connect", "foot", "nmtui-connect")
        if not shutil.which("nmtui-connect"):
            connect.set_sensitive(False)
            connect.set_tooltip_text("Install NetworkManager to connect to a network")
        self.tool(row, "Edit", "nm-connection-editor")
        row, self.displays = self.row("Display")
        self.tool(row, "Configure", "wdisplays")
        row, self.wallpaper = self.row("Background")
        self.control(row, "Choose…", self.choose_background)
        self.reset = self.control(row, "Reset", lambda: self.apply_background(None))
        row, label = self.row("Account")
        label.set_text(GLib.get_user_name())
        self.tool(row, "Password", "foot", "passwd")
        self.control(row, "Lock", self.shell.lock)
        self.connect("focus-in-event", self.refresh)
        self.show_all()

    def row(self, title):
        row = Gtk.Box(spacing=8)
        row.get_style_context().add_class("setting")
        self.rows.add(row)
        label = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row.pack_start(label, True, True, 0)
        heading = Gtk.Label(label=title, xalign=0)
        heading.get_style_context().add_class("heading")
        label.add(heading)
        detail = Gtk.Label(xalign=0)
        detail.set_ellipsize(Pango.EllipsizeMode.END)
        detail.get_style_context().add_class("muted")
        label.add(detail)
        return row, detail

    def control(self, row, title, callback):
        button = Gtk.Button(label=title)
        button.set_valign(Gtk.Align.CENTER)
        button.connect("clicked", lambda _: callback())
        row.pack_start(button, False, False, 0)
        return button

    def tool(self, row, title, command, *args):
        button = self.control(row, title, lambda: self.shell.spawn(command, *args))
        if not shutil.which(command):
            button.set_sensitive(False)
            button.set_tooltip_text(command + " is unavailable")
        return button

    def query(self, command, callback):
        # Device discovery is asynchronous to keep the panel responsive.
        flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE
        try:
            process = Gio.Subprocess.new(command, flags)
        except GLib.Error:
            callback(None)
            return

        def complete(proc, result):
            _, output, _ = proc.communicate_utf8_finish(result)
            if self.get_visible():
                callback(output.strip() if proc.get_successful() else None)

        process.communicate_utf8_async(None, None, complete)

    def refresh(self, *_):
        monitor = self.get_display().get_monitor_at_window(self.get_window())
        if monitor:
            size = monitor.get_geometry()
            self.displays.set_text(f"{size.width} × {size.height}  ·  {monitor.get_scale_factor()}× scale")
        path = self.shell.wallpaper.path
        self.wallpaper.set_text(path.name if path else "REGIS default")
        self.reset.set_sensitive(self.shell.wallpaper.preference.exists())
        self.query(["nmcli", "-g", "STATE", "general"], self.show_network)
        for node in self.audio:
            self.read_audio(node)

    def show_network(self, state):
        self.network.set_text(state.capitalize() if state else "NetworkManager unavailable")

    def read_audio(self, node):
        status, mute = self.audio[node]

        def display(value):
            mute.set_sensitive(bool(value))
            muted = value and "[MUTED]" in value
            mute.set_label("Unmute" if muted else "Mute")
            if not value:
                status.set_text("No device available")
            elif muted:
                status.set_text("Muted")
            else:
                try:
                    status.set_text(f"{float(value.split()[-1]):.0%}")
                except ValueError:
                    status.set_text(value)

        self.query(["wpctl", "get-volume", node], display)

    def toggle_audio(self, node):
        self.audio[node][1].set_sensitive(False)

        def done(result):
            if result is None:
                self.shell.report("Could not change mute state. Check the device in the mixer.")
            self.read_audio(node)

        self.query(["wpctl", "set-mute", node, "toggle"], done)

    def choose_background(self):
        dialog = Gtk.FileChooserNative.new(
            "Choose background", self, Gtk.FileChooserAction.OPEN, "Use image", "Cancel"
        )
        images = Gtk.FileFilter()
        images.set_name("PNG and JPEG images")
        images.add_mime_type("image/jpeg")
        images.add_mime_type("image/png")
        dialog.add_filter(images)
        if dialog.run() == Gtk.ResponseType.ACCEPT:
            self.apply_background(Path(dialog.get_filename()))
        dialog.destroy()

    def apply_background(self, path):
        try:
            self.shell.wallpaper.set(path)
        except (OSError, GLib.Error, ValueError) as error:
            self.shell.report(error)
        self.refresh()

    def on_key(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        return False
