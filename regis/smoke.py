"""Keyboard and persistence checks on a disposable QEMU home disk."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import threading

from desktop.check_session import focused, output, press, wait_for, run_approved
from .client import SCENARIOS, open_gateway
from .call import Bridge, active
from .diagnostics import BUNDLE, SAMPLE, measure


def check_document(directory, previous):
    document = directory / "Boot check.txt"
    text = "REGIS desktop persistence check"
    if previous:
        assert document.read_text().strip() == text, "Saved work did not survive"
    else:
        document.touch(exist_ok=True)
    with TemporaryDirectory() as config_home:
        env = {
            **os.environ,
            "GSETTINGS_BACKEND": "memory",
            "XDG_CONFIG_HOME": config_home,
            "XDG_DATA_HOME": config_home,
        }
        editor = subprocess.Popen(["mousepad", "--disable-server", str(document)], env=env)
        try:
            wait_for("document open", lambda: document.name in subprocess.check_output(
                ["wlrctl", "window", "list"], text=True))
            focused("mousepad")
            if not previous:
                time.sleep(0.3)
                press("ctrl", "a")
                subprocess.run(["wtype", "-s", "20", text, "-s", "50"], check=True)
                press("ctrl", "s")
                wait_for("saved document", lambda: document.read_text().strip() == text)
            press("alt", "F4")
            editor.wait(timeout=10)
        finally:
            if editor.poll() is None:
                editor.terminate()
                editor.wait(timeout=5)


@contextmanager
def video_call():
    # The browser never requests a physical microphone or camera.
    with TemporaryDirectory() as profile, Bridge(test=True) as bridge:
        threading.Thread(target=bridge.serve_forever, daemon=True).start()
        prefs = Path(profile) / "user.js"
        prefs.write_text('user_pref("media.autoplay.default", 0);\n'
                         'user_pref("media.peerconnection.ice.obfuscate_host_addresses", false);\n'
                         'user_pref("browser.shell.checkDefaultBrowser", false);\n')
        browser = subprocess.Popen(["firefox-esr", "--no-remote", "--profile", profile, bridge.url],
                                   env={**os.environ, "MOZ_ENABLE_WAYLAND": "1"})

        def media():
            windows = output("wlrctl", "window", "list").stdout.splitlines()
            return next((w for w in windows if "Media verified" in w), "")

        try:
            wait_for("two-way local WebRTC audio and video", media, timeout=30)
            wait_for("verified call signal", active)
            app = media().split(":", 1)[0]
            focused(app)
            yield
            focused(app)
            before = media()
            wait_for("media still flowing after review", lambda: media() and media() != before)
        finally:
            bridge.shutdown()
            browser.terminate()
            browser.wait(timeout=10)


def check_approval(directory):
    # Fresh fixture for each keyboard test, separate from the persistent stop check.
    with TemporaryDirectory() as tmp:
        state = Path(tmp) / "regis"
        state.mkdir()
        with closing(open_gateway(state / "simulation.sqlite3")) as gateway:
            plan = gateway.propose(SCENARIOS["editor"][1])
            review = subprocess.Popen([sys.executable, "-P", "-m", "regis.review"],
                                      env={**os.environ, "XDG_STATE_HOME": tmp})
            try:
                focused("org.regis.Review")
                time.sleep(0.4)
                subprocess.run(["grim", str(directory / "review.png")], check=True)
                press("alt", "1")
                press("alt", "a")
                wait_for("one approval, one skipped", lambda: [
                    row["state"] for row in gateway.review(plan)] == ["approved", "skipped"])
                run_approved("org.regis.Review")
                wait_for("selected change applied", lambda: gateway.status()["resources"]["editor"])
                subprocess.run(["wtype", "-s", "20", "-k", "Escape", "-s", "100"], check=True)
                review.wait(timeout=10)
            finally:
                if review.poll() is None:
                    review.terminate()
                    review.wait(timeout=5)


def check_stop(directory, previous):
    database = directory / "stop.sqlite3"
    if previous:
        assert database.is_file(), "Missing safety database after boot"
    with closing(open_gateway(database)) as gateway:
        if previous:
            assert gateway.status()["stopped"], "Stop cleared across boots"
            assert gateway.audit(), "Missing audit history"
            plan = gateway.plans()[0]
            assert [s["state"] for s in gateway.review(plan)] == ["done", "interrupted"]
            print("Verified document, stop, audit and cleared approval from previous boot")
        else:
            plan = gateway.propose(SCENARIOS["editor"][1])
            gateway.approve(plan, [0, 1])
            gateway.step(plan)
            started = time.monotonic()
            subprocess.run([sys.executable, "-P", "-m", "regis", "--db", str(database),
                            "stop"], check=True, stdout=subprocess.DEVNULL)
            print(f"Simulated CLI stop took {time.monotonic() - started:.3f} seconds")
        assert gateway.status()["stopped"]
        assert gateway.status()["resources"]["editor"]
        assert gateway.status()["resources"]["default"] == "viewer"


def main():
    if (not Path("/etc/regis-test-root").exists() or not Path("/home").is_mount()
            or not Path("/home/.regis-smoke").is_file()):
        raise SystemExit("This check requires a REGIS test guest.")
    directory = Path.home() / ".regis-boot-check"
    directory.mkdir(mode=0o700, exist_ok=True)
    marker = directory / "complete"
    previous = marker.exists()
    with closing(open_gateway()) as gateway:
        if previous:
            assert gateway.status()["stopped"], "Live emergency stop lost across boot"
            gateway.resume()
    press("logo", "Return")
    focused("foot")
    check_document(directory, previous)
    focused("foot")
    press("logo", "a")
    focused("org.regis.Assistant")
    press("alt", "F4")
    focused("foot")
    # Restricted QEMU DHCP omits the default route Firefox uses to select
    # a local ICE address. Modify only the live connection. The QEMU host
    # still blocks outbound traffic throughout the smoke test.
    routes = [s.split() for s in Path("/proc/net/route").read_text().splitlines()[1:]]
    if not any(r[1] == "00000000" for r in routes):
        nic = next(r[0] for r in routes if r[1] == "0002000A")
        subprocess.run(["nmcli", "device", "modify", nic, "+ipv4.routes",
                        "0.0.0.0/0 10.0.2.2"], check=True)
    from .shared import preview
    print("Print queues:", list(preview({"op": "restart_printing"})["queues"]))
    challenge = subprocess.run(["pkcheck", "--action-id", "org.regis.shared",
                                "--process", str(os.getpid())], capture_output=True)
    if challenge.returncode != 2:
        raise RuntimeError(f"Expected administrator challenge: {challenge.returncode} {challenge.stderr}")
    with TemporaryDirectory() as export:
        subprocess.run(["libreoffice", "-env:UserInstallation=" + Path(export).as_uri() + "/profile",
                        "--headless", "--convert-to", "pdf", "--outdir", export,
                        str(directory / "Boot check.txt")], check=True, timeout=20)
        assert (Path(export) / "Boot check.pdf").read_bytes().startswith(b"%PDF-")
    from .benchmark import check_end, exercise
    with check_end() as adjust, video_call():
        check_approval(directory)
        exercise(directory)
        adjust()
    focused("foot")
    check_stop(directory, previous)
    tools = directory / "tools"
    if not (tools / "bin/pip").exists():
        subprocess.run([sys.executable, "-m", "venv", str(tools)], check=True)
    subprocess.run([str(tools / "bin/pip"), "--version"], check=True)
    if BUNDLE.is_dir():
        for result in measure(BUNDLE / "runtime/llama-server", BUNDLE / "qwen3-0.6b.gguf",
                              SAMPLE, 2, 2):
            print(result)
            if not result["quantities_match"]:
                raise ValueError("The model's quantities did not match the sample")
            if result["already_loaded"] and result["seconds"] > 10:
                raise RuntimeError("Warm diagnostic exceeded 10 seconds")
    with closing(open_gateway()) as gateway:
        from .agent import PORT
        if PORT.exists():
            from .agent_trial import verify
            verify(gateway)
        gateway.stop()
    marker.touch()
    print("Desktop workflow checks passed")


if __name__ == "__main__":
    main()
