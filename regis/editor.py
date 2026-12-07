"""User-scoped text/plain associations, with no command or MIME input."""
import hashlib
from pathlib import Path
import re


def preview(action):
    from gi.repository import Gio
    target = action["desktop"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,220}\.desktop", target):
        raise ValueError("Choose an installed desktop entry by ID.")
    current = Gio.AppInfo.get_default_for_type("text/plain", False)
    if not current or not current.get_id():
        raise ValueError("No recoverable plain-text default")
    app = next((a for a in Gio.AppInfo.get_all() if a.get_id() == target), None)
    digest = None
    if app:
        if "text/plain" not in (app.get_supported_types() or []):
            raise ValueError("This app does not advertise plain-text support")
        digest = hashlib.sha256(Path(app.get_filename()).read_bytes()).hexdigest()
    return dict(current=current.get_id(), target=target, digest=digest, type="text/plain")


def apply(action, expected, check):
    from gi.repository import Gio
    now = preview(action)
    if not now["digest"] or now["current"] != expected["current"]:
        raise ValueError("Editor missing or default changed. Review again.")
    if expected["digest"] and expected["digest"] != now["digest"]:
        raise ValueError("Editor changed. Review again.")
    app = Gio.DesktopAppInfo.new(action["desktop"])
    check()
    app.set_as_default_for_type("text/plain")
    after = preview(action)
    if after["current"] != action["desktop"]:
        raise ValueError("Cannot verify the new text editor")
    return after
