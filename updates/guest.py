"""Report startup health from the mapped REGIS panel in the QEMU test image."""

from contextlib import closing
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile


PORT = Path("/dev/virtio-ports/org.regis.ready")


def login_phase(phase):
    if phase not in ("login", "session", "reject-smoke"):
        raise ValueError("Invalid sign-in phase")
    if PORT.exists():
        with PORT.open("wb", buffering=0) as port:
            port.write(json.dumps({"phase": phase}).encode() + b"\n")
    if phase == "reject-smoke":
        subprocess.run(["systemctl", "poweroff", "--no-block"], check=True)


def health():
    from regis.client import open_gateway

    home = Path("/home")
    if not home.is_mount() or home.stat().st_dev != os.stat("/dev/vdb").st_rdev:
        raise RuntimeError("Persistent home disk is unavailable")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if not state.resolve().is_relative_to(home):
        raise RuntimeError("Gateway state must be on the persistent home disk")
    result = subprocess.check_output(
        ["gdbus", "call", "--session", "--dest", "org.regis.Shell",
         "--object-path", "/org/regis/Shell", "--method", "org.gtk.Actions.Describe", "ready"],
        text=True, timeout=10,
    )
    if "<true>" not in result:
        raise RuntimeError("Desktop panel is unavailable")
    with closing(open_gateway()) as gateway:
        # The previous boot cannot attest to a call still being active.
        gateway.set_call(False)
    memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    return {
        "ready": True,
        "compositor": Path("/etc/regis-compositor").read_text().strip(),
        "kernel": os.uname().release,
        "vcpus": os.cpu_count(),
        "startup_seconds": float(Path("/proc/uptime").read_text().split()[0]),
        "memory_total_kib": int(memory["MemTotal"].split()[0]),
        "memory_available_kib": int(memory["MemAvailable"].split()[0]),
    }


def smoke():
    with tempfile.TemporaryFile("w+b") as log:
        proc = subprocess.Popen(
            [sys.executable, "-P", "-m", "regis.smoke"],
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        timed_out = False
        timeout = 270 if Path("/dev/virtio-ports/org.regis.ollama").exists() else 90
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            returncode = 1
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if proc.poll() is None:
                proc.wait()
        log.seek(max(0, os.fstat(log.fileno()).st_size - 4096))
        output = log.read(4096).decode("utf-8", errors="replace")
        if timed_out:
            output = f"Timed out after {timeout} seconds\n" + output
        return {"passed": returncode == 0, "output": output}


def report(port, check):
    try:
        result = check()
    except Exception as exc:
        # Relay startup errors even if the gateway cannot be imported.
        result = {"error": str(exc)[:4096]}
    port.write(json.dumps(result).encode() + b"\n")
    return result


def main():
    if len(sys.argv) > 1:
        login_phase(sys.argv[1])
        return
    # The shell may restart during one guest boot.
    marker = Path(os.environ["XDG_RUNTIME_DIR"]) / "regis-boot-reported"
    if marker.exists():
        return
    with PORT.open("r+b", buffering=0) as port:
        status = report(port, health)
        reply = json.loads(port.readline(4096))
        marker.touch()
        if reply["smoke"]:
            if status.get("ready"):
                report(port, smoke)
            subprocess.run(["systemctl", "poweroff"], check=True)
        elif reply.get("retry"):
            subprocess.run(["systemctl", "poweroff"], check=True)
        elif reply["notice"] or not status.get("ready"):
            message = reply["notice"] or "REGIS startup check failed. See the VM host log."
            subprocess.run(["notify-send", "-u", "critical", "REGIS startup", message], check=True)


if __name__ == "__main__":
    main()
