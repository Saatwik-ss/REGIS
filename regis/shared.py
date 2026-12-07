#!/usr/bin/python3 -I
"""Also installed as a root-owned polkit helper; never imports user modules."""

import hashlib
import json
import os
import re
import select
import signal
import shutil
import tempfile
import subprocess
import sys
from pathlib import Path


HELPER = "/usr/libexec/regis-shared"
POLICY = "/usr/share/polkit-1/actions/org.regis.shared.policy"
ADMIN = {"kernel_setting": "Change guest kernel setting",
         "terminate_process": "Force-stop guest process",
         "repair_terminal": "Restore guest terminal executable"}
TUNABLES = {"vm.swappiness": (0,100), "vm.vfs_cache_pressure": (50,200)}
FOOT = Path("/usr/bin/foot")
FACTORY = Path("/usr/libexec/regis-foot")
PROFILES = {
    "performance": "Higher performance can reduce battery life.",
    "power-saver": "Longer battery life can reduce performance.",
    "balanced": "Balance performance and battery use.",
}


def _run(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=45, cwd="/")
    if result.returncode:
        raise ValueError(result.stderr.strip() or "System service request failed")
    return result.stdout.strip()


def _cups():
    import cups

    return cups.Connection(host="/run/cups/cups.sock")


def preview(action):
    op = action["op"]
    if op in ADMIN:
        if (not Path("/dev/virtio-ports/org.regis.ollama").is_char_device()
                or Path("/sys/class/dmi/id/sys_vendor").read_text().strip() != "QEMU"
                or not Path("/etc/regis-test-root").is_file()):
            raise ValueError("Isolated REGIS guest required")
        if op == "kernel_setting":
            key, value = action["key"], action["value"]
            if key not in TUNABLES or not re.fullmatch("[0-9]{1,3}", value):
                raise ValueError("Unsupported kernel setting")
            low, high = TUNABLES[key]
            if not low <= int(value) <= high:
                raise ValueError(f"Choose {low} to {high}")
            node = Path("/proc/sys") / key.replace(".", "/")
            return dict(current=node.read_text().strip(), node=str(node), proposed=str(int(value)))
        if op == "repair_terminal":
            if FOOT.is_symlink():
                raise ValueError("Unexpected link at terminal path. Reboot to restore the image.")
            return dict(current=hashlib.sha256(FOOT.read_bytes()).hexdigest() if FOOT.exists() else None,
                        factory=hashlib.sha256(FACTORY.read_bytes()).hexdigest())
        pid = action["pid"]
        if not re.fullmatch("[1-9][0-9]{1,7}", pid):
            raise ValueError("Choose a guest application PID")
        proc = Path("/proc") / pid
        exe = os.readlink(proc / "exe")
        cmdline = (proc / "cmdline").read_bytes()
        if (proc.stat().st_uid != 1000 or int(pid) == os.getpid()
                or Path(exe).name in ("systemd","labwc","sway","lxpolkit","dbus-daemon")
                or b"regis." in cmdline or b"/opt/regis/" in cmdline):
            raise ValueError("Protected process. Choose a personal application.")
        start = (proc / "stat").read_text().rsplit(")",1)[1].split()[19]
        return dict(pid=pid, executable=exe, start=start, uid=1000,
                    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                    identity=hashlib.sha256(cmdline).hexdigest())
    if op == "set_power" and action["profile"] in PROFILES:
        current = _run("/usr/bin/powerprofilesctl", "get")
        if current not in PROFILES:
            raise ValueError("Unrecognized power profile")
        return {"current": current, "impact": PROFILES[action["profile"]]}
    if op not in ("pause_queue", "resume_queue", "restart_printing"):
        raise ValueError("Unknown shared control")
    connection = _cups()
    printers = connection.getPrinters()
    if op != "restart_printing":
        queue = action["queue"]
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,126}", queue) or queue not in printers:
            raise ValueError("Unknown local print queue")
        printers = {queue: printers[queue]}
    queues = {}
    for name, info in sorted(printers.items()):
        queues[name] = {"paused": info["printer-state"] == 5, "jobs": []}
    for job, info in sorted(connection.getJobs(which_jobs="not-completed", my_jobs=False,
                                               requested_attributes=["job-id", "job-printer-uri", "job-state"]).items()):
        name = info["job-printer-uri"].rsplit("/", 1)[-1]
        if name in queues:
            queues[name]["jobs"].append({"id": job, "state": info["job-state"]})
        elif op == "restart_printing":
            raise ValueError("Cannot identify all affected queues")
    return {"queues": queues}


def _digest(details):
    return hashlib.sha256(json.dumps(details, sort_keys=True).encode()).hexdigest()


def _apply(action):
    op = action["op"]
    if op == "set_power":
        _run("/usr/bin/powerprofilesctl", "set", action["profile"])
    elif op == "restart_printing":
        _run("/usr/bin/systemctl", "restart", "cups.service")
    elif op == "pause_queue":
        _cups().disablePrinter(action["queue"])
    elif op == "resume_queue":
        _cups().enablePrinter(action["queue"])
    else:
        raise ValueError("Unknown shared control")


def _helper():
    if os.geteuid() != 0 or not os.environ.get("PKEXEC_UID"):
        raise ValueError("Administrator authentication required")
    action = json.loads(sys.argv[1])
    if _digest(preview(action)) != sys.argv[2]:
        raise ValueError("Shared service changed. Request a fresh review.")
    # The caller checks the stop and permission again after authentication.
    print("ready", flush=True)
    if not select.select([sys.stdin], [], [], 10)[0] or sys.stdin.readline(4) != "go\n":
        raise ValueError("Request cancelled")
    op = action["op"]
    if op not in ADMIN:
        _apply(action)
        return
    if os.environ["PKEXEC_UID"] != "1000":
        raise ValueError("Guest administrator required")
    def verified():
        details = preview(action)
        if _digest(details) != sys.argv[2]:
            raise ValueError("Target changed after review")
        return details
    if op == "terminate_process":
        # Pin this process before checking identity. Never signal a reused PID.
        fd = os.pidfd_open(int(action["pid"]))
        try:
            verified()
            os.setgroups([])
            os.setgid(1000)
            os.setuid(1000)
            signal.pidfd_send_signal(fd,signal.SIGKILL)
            if not select.select([fd],[],[],3)[0]:
                raise ValueError("Process exit unconfirmed")
        finally:
            os.close(fd)
    elif op == "kernel_setting":
        info = verified()
        Path(info["node"]).write_text(info["proposed"]+"\n")
    elif op == "repair_terminal":
        verified()
        with tempfile.TemporaryDirectory(dir=FOOT.parent) as tmp:
            candidate = Path(tmp)/"foot"
            shutil.copyfile(FACTORY,candidate)
            candidate.chmod(0o755)
            candidate.replace(FOOT)


def execute(action, before, check):
    for path in (HELPER, POLICY):
        info = Path(path).stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Shared control installation is unsafe")
    check()
    command = ["/usr/bin/pkexec", HELPER, json.dumps(action), _digest(before)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, cwd="/") as process:
        if process.stdout.readline().strip() != "ready":
            raise ValueError(process.stderr.read().strip() or "Administrator approval denied")
        check()
        _, error = process.communicate("go\n")
        if process.returncode:
            raise ValueError(error.strip() or "System service request failed")
    op = action["op"]
    if op == "terminate_process":
        return {"exited": before}
    after = preview(action)
    if op == "kernel_setting" and after["current"] != before["proposed"]:
        raise ValueError("Kernel did not confirm the setting")
    if op == "repair_terminal" and after["current"] != before["factory"]:
        raise ValueError("Restoration could not be verified")
    if op == "set_power" and after["current"] != action["profile"]:
        raise ValueError("Power profile change could not be verified")
    if op in ("pause_queue", "resume_queue"):
        if after["queues"][action["queue"]]["paused"] != (op == "pause_queue"):
            raise ValueError("Queue state change could not be verified")
    if op == "restart_printing" and before["queues"].keys() != after["queues"].keys():
        raise ValueError("Some print queues did not recover")
    return after


if __name__ == "__main__":
    try:
        _helper()
    except Exception as error:
        sys.exit(str(error))
