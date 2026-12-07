"""Shared entry points for the desktop and terminal simulation."""

import os
from pathlib import Path

from .gateway import Gateway


SCENARIOS = {
    "editor": ("Set up a text editor", [
        {"op": "install_app", "target": "editor"},
        {"op": "set_default", "target": "editor"},
    ]),
    "call": ("Prioritize a video call", [
        {"op": "lower_priority", "target": "build"},
        {"op": "pause_service", "target": "sync"},
    ]),
    "files": ("Archive notes", [
        {"op": "move_file", "target": "notes", "destination": "archive"},
    ]),
    "power": ("Switch to power saving", [
        {"op": "set_power", "target": "power", "profile": "power-saver"},
    ]),
    "queue": ("Pause the office print queue", [
        {"op": "pause_queue", "target": "office"},
    ]),
    "printing": ("Restart the printing service", [
        {"op": "restart_printing", "target": "printing"},
    ]),
    "inspect": ("Inspect build priority", [{"op": "inspect", "target": "build"}]),
    "prohibited": ("Check a prohibited request", [{"op": "disable_audit"}]),
}


def open_gateway(path=None):
    if path is None:
        state = Path(os.environ.get("XDG_STATE_HOME", ""))
        if not state.is_absolute():
            state = Path.home() / ".local" / "state"
        directory = state / "regis"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / "simulation.sqlite3"
    return Gateway(path)
