"""Exercise the actual session and keyboard shortcuts in a private headless compositor."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def output(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=5)


def wait_for(label, check, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            print(label, flush=True)
            return
        time.sleep(0.1)
    windows = output("wlrctl", "window", "list")
    raise RuntimeError(f"Timed out waiting for {label}. Windows: {windows.stdout} {windows.stderr}")


def press(modifier, key):
    # Include a second key and brief hold so GTK3's Wayland keymap sees the key before wtype exits.
    subprocess.run(
        ["wtype", "-s", "20", "-M", modifier, "-s", "20", "-k", key,
         "-s", "20", "-m", modifier, "-p", "Shift_L", "-s", "100"],
        check=True,
    )


def run_approved(app):
    # A committed approval can precede GTK replacing the footer and
    # registering the new mnemonic. Wait for the compositor's new title.
    wait_for("approved controls visible", lambda: output(
        "wlrctl", "window", "find", "app_id:" + app, "state:active",
        "title:REGIS · Approved steps").returncode == 0)
    time.sleep(.4)
    press("alt", "n")


def focused(app):
    wait_for(f"focus on {app}", lambda: output(
        "wlrctl", "window", "find", "app_id:" + app, "state:active"
    ).returncode == 0)


def exercise(args):
    start = Path(__file__).with_name("start")
    compositor = subprocess.Popen(["sh", str(start), args.compositor])
    try:
        wait_for("mapped panel", lambda: "<true>" in output(
            "gdbus", "call", "--session", "--dest", "org.regis.Shell",
            "--object-path", "/org/regis/Shell", "--method", "org.gtk.Actions.Describe", "ready"
        ).stdout)
        runtime = Path(os.environ["XDG_RUNTIME_DIR"])
        os.environ["WAYLAND_DISPLAY"] = next(p.name for p in runtime.glob("wayland-*") if p.is_socket())
        if args.screenshot:
            press("logo", "r")
            focused("org.regis.Assistant")
            time.sleep(0.5)
            with args.screenshot.open("xb") as file:
                subprocess.run(["grim", "-"], stdout=file, check=True)
            press("alt", "F4")
            wait_for("review closed", lambda: output(
                "wlrctl", "window", "find", "app_id:org.regis.Assistant"
            ).returncode == 1)
        press("logo", "Return")
        focused("foot")
        press("logo", "i")
        focused("org.regis.Shell")
        wait_for("settings window", lambda: output(
            "wlrctl", "window", "find", "title:Settings", "state:active"
        ).returncode == 0)
        press("alt", "F4")
        focused("foot")
        press("logo", "d")
        focused("org.regis.Shell")
        press("alt", "Tab")
        focused("foot")
        press("alt", "Tab")
        focused("org.regis.Shell")
        subprocess.run(["wtype", "-s", "250", "-k", "Escape", "-s", "100"], check=True)
        focused("foot")
        press("logo", "2")
        press("logo", "d")
        focused("org.regis.Shell")
        press("logo", "1")
        focused("foot")
        press("logo", "2")
        focused("org.regis.Shell")
        press("alt", "F4")
        press("logo", "1")
        focused("foot")
        press("logo", "r")
        focused("org.regis.Assistant")
        press("alt", "F4")
        focused("foot")
        press("alt", "F4")
    finally:
        compositor.terminate()
        compositor.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compositor", choices=("sway", "labwc"))
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    if os.environ.get("REGIS_TEST_SESSION") == "1":
        exercise(args)
        return
    with tempfile.TemporaryDirectory() as tmp:
        env = {
            "HOME": tmp, "XDG_RUNTIME_DIR": tmp, "PATH": "/usr/bin:/bin", "SHELL": "/bin/sh",
            "WLR_BACKENDS": "headless", "WLR_HEADLESS_OUTPUTS": "1",
            "WLR_RENDERER": "pixman", "GDK_BACKEND": "wayland",
            "LANG": "C.UTF-8", "REGIS_TEST_SESSION": "1",
        }
        result = subprocess.run(["dbus-run-session", "--", sys.executable, *sys.argv], env=env)
        # The document portal unmounts its private FUSE filesystem after the bus exits.
        wait_for("session mounts released", lambda: tmp + "/" not in Path("/proc/self/mountinfo").read_text())
        sys.exit(result.returncode)


if __name__ == "__main__":
    main()
