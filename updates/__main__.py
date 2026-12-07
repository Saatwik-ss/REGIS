"""Host CLI for signed boot trials in a disposable Linux VM."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys

from .store import Store, UpdateError
from .ollama import bridge


def display_environment():
    env = os.environ.copy()
    # WSL systemd may own the runtime directory while WSLg owns the socket.
    # An absolute Wayland socket path preserves the user's runtime directory.
    name = env.get("WAYLAND_DISPLAY") or "wayland-0"
    local = Path(env.get("XDG_RUNTIME_DIR", "/run/user/" + str(os.getuid()))) / name
    wslg = Path("/mnt/wslg/runtime-dir") / name
    if not local.is_socket() and wslg.is_socket():
        env["WAYLAND_DISPLAY"] = str(wslg)
        env["GDK_BACKEND"] = "wayland"
    elif not local.is_socket() and not env.get("DISPLAY"):
        raise UpdateError("No graphical display available. Start WSLg or use --headless.")
    if (not env.get("PULSE_SERVER") or (
            env["PULSE_SERVER"] == "unix:/mnt/wslg/PulseServer"
            and not Path("/mnt/wslg/PulseServer").is_socket())):
        for candidate in ("/mnt/wslg/PulseServer", "/mnt/wslg/runtime-dir/pulse/native"):
            if Path(candidate).is_socket():
                env["PULSE_SERVER"] = f"unix:{candidate}"
                break
    return env


class StartupFailure(UpdateError):
    """A boot attempt failed before the panel and gateway became ready."""


def read_report(stream):
    line = stream.readline(65536)
    if not line:
        return None
    if not line.endswith(b"\n"):
        raise UpdateError("Guest did not finish its boot report")
    report = json.loads(line)
    if not isinstance(report, dict):
        raise UpdateError("Invalid guest boot report")
    print(json.dumps(report), flush=True)
    return report


def shutdown_reason(monitor):
    # -no-reboot converts a guest reset into a SHUTDOWN event. Restarting
    # outside QEMU gives the controller a chance to verify the next image.
    with monitor.makefile("rb") as events:
        for line in events:
            event = json.loads(line)
            if "QMP" in event:
                monitor.sendall(b'{"execute":"qmp_capabilities"}\n')
            if event.get("event") == "SHUTDOWN":
                return event["data"]["reason"]
    return None


def audio_options(graphical, smoke, microphone, server=None):
    playback = graphical and not smoke
    if microphone and not playback:
        raise UpdateError("Microphone requires an interactive desktop")
    backend = "pa" if playback else "none"
    codec = "hda-duplex" if microphone else "hda-output"
    voices = "" if microphone else ",in.voices=0"
    target = f",server={server.replace(',', ',,')}" if playback and server else ""
    return ["-audiodev", backend + ",id=sound" + target + voices,
            "-device", "ich9-intel-hda", "-device", codec + ",audiodev=sound"]


def qemu_options(args, graphical, pulse_server=None):
    resolution = getattr(args, "resolution", "1152x720")
    try:
        width, height = (int(part) for part in resolution.lower().split("x", 1))
        if width < 640 or height < 480:
            raise ValueError
    except ValueError as exc:
        raise UpdateError("Resolution must be WIDTHxHEIGHT (at least 640x480)") from exc
    options = [
        "-name", "REGIS", "-m", str(args.memory), "-smp", str(getattr(args,"cpus",2)),
        "-device", f"VGA,edid=on,xres={width},yres={height}",
        "-no-reboot", "-boot", "strict=on", "-monitor", "none", "-serial", "stdio",
        "-nic", "user,model=virtio-net-pci" + (",restrict=on" if args.smoke_test else ""),
        "-device", "virtio-tablet-pci",
        "-display", "gtk,zoom-to-fit=on" if graphical else "none",
    ]
    options.extend(audio_options(graphical, args.smoke_test, args.microphone, server=pulse_server))
    if args.smoke_test:
        options += ["-fw_cfg", "name=opt/regis/smoke,string=1"]
    if args.kvm:
        options += ["-enable-kvm", "-cpu", "host"]
    return options


def check_startup(host, reports, args):
    """Wait for panel health. Password entry has no time limit."""
    host.settimeout(args.timeout)
    waiting = False
    signed_in = False
    while True:
        report = read_report(reports)
        if not report or "phase" not in report:
            return report, waiting
        phase = report["phase"]
        if phase == "reject-smoke":
            raise UpdateError("Smoke tests require a disposable test home")
        if signed_in:
            raise StartupFailure("The session ended before the desktop became ready")
        if phase == "login" and not args.smoke_test:
            waiting = True
            host.settimeout(None)
        elif phase == "session":
            waiting = False
            signed_in = True
            host.settimeout(args.timeout)


def run_session(store, args, token, host, proc, shutdown):
    with host.makefile("rb") as reports:
        try:
            health, waiting = check_startup(host, reports, args)
        except TimeoutError as exc:
            raise StartupFailure("Timed out waiting for the desktop and gateway") from exc
        if health is None:
            result = proc.wait(timeout=10)
            reason = shutdown.result(timeout=10)
            if reason in ("host-ui", "host-signal") or (waiting and reason == "guest-shutdown"):
                store.cancel(token)
                return False
            if result and reason is None:
                raise UpdateError("QEMU failed to start. See the host diagnostic above")
            raise StartupFailure("Guest did not finish its boot report")
        ready = health.get("ready") is True
        notice = store.ready(token) if ready else None
        if notice:
            print(notice, flush=True)
        response = {"notice": notice, "smoke": args.smoke_test, "retry": not ready}
        host.sendall(json.dumps(response).encode() + b"\n")
        if not ready:
            # New guests power off cleanly on a negative health report.
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            raise StartupFailure("Desktop or gateway startup failed")
        if args.smoke_test:
            host.settimeout(300 if getattr(args,"ollama",False) else 120)
            checks = read_report(reports)
            if proc.wait(timeout=60) or not checks or checks.get("passed") is not True:
                raise UpdateError("Guest workflow checks failed")
            return False

        # A second sign-in may start another reporter in the same boot.
        host.settimeout(None)
        while (report := read_report(reports)) is not None:
            if "phase" not in report:
                host.sendall(b'{"notice":null,"smoke":false}\n')
        if proc.wait(timeout=10):
            raise UpdateError("QEMU exited unexpectedly")
        return shutdown.result(timeout=10) == "guest-reset"


def run_vm(store, args, token, disk, command, env):
    host, guest = socket.socketpair()
    monitor, qmp = socket.socketpair()
    with host, guest, monitor, qmp, ThreadPoolExecutor(max_workers=1) as workers, \
            bridge(getattr(args, "ollama", False)) as (ports, fds):
        cmd = [
            *command,
            "-drive", "if=none,id=system,format=raw,snapshot=on,file=" + str(disk).replace(",", ",,"),
            "-device", "virtio-blk-pci,drive=system,bootindex=1",
            "-drive", "if=none,id=home,format=raw,file=" + str(args.home).replace(",", ",,"),
            "-device", "virtio-blk-pci,drive=home",
            "-device", "virtio-serial-pci",
            *ports,
            "-chardev", f"socket,id=report,fd={guest.fileno()}",
            "-device", "virtserialport,chardev=report,name=org.regis.ready",
            "-chardev", f"socket,id=qmp,fd={qmp.fileno()}",
            "-mon", "chardev=qmp,mode=control",
        ]
        proc = subprocess.Popen(cmd, env=env, pass_fds=(guest.fileno(), qmp.fileno(), *fds))
        guest.close()
        qmp.close()
        shutdown = workers.submit(shutdown_reason, monitor)
        try:
            return run_session(store, args, token, host, proc, shutdown)
        finally:
            if proc.poll() is None:
                # Give systemd a chance to unmount home before stopping a hung boot.
                try:
                    monitor.sendall(b'{"execute":"system_powerdown"}\n')
                    proc.wait(timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    proc.terminate()
                    proc.wait()
            # Release this VM's cached disk pages without terminating other
            # WSL applications or changing global memory settings.
            for image in (disk, args.home):
                try:
                    with open(image, "rb") as source:
                        os.posix_fadvise(source.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                except (OSError, AttributeError):
                    pass


def boot(store, args):
    if sys.platform != "linux":
        raise UpdateError("Run the QEMU boot harness on a Linux host")
    import fcntl

    qemu = shutil.which("qemu-system-x86_64")
    if not qemu:
        raise UpdateError("Install qemu-system-x86 before starting a trial")
    if args.memory <= 0 or args.timeout <= 0:
        raise UpdateError("Memory and timeout must be positive")
    graphical = not args.headless and (not args.smoke_test or args.show_window)
    env = display_environment() if graphical else None
    if args.kvm and not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise UpdateError("KVM unavailable. Retry without --kvm.")
    command = [qemu, *qemu_options(args, graphical, pulse_server=env.get("PULSE_SERVER") if env else None)]
    args.home = args.home.resolve(strict=True)

    with (store.path / "vm.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = args.previous
        if args.menu:
            state = store.status()
            print(f"1. Start REGIS ({state['active']})")
            print(f"2. Roll back ({state['previous'] or 'unavailable'})")
            choice = input("Select 1 or 2: ").strip()
            if choice not in ("1", "2"):
                raise UpdateError("Boot cancelled")
            previous = choice == "2"

        while True:
            token, disk = store.start(args.home, previous=previous)
            previous = False
            print(f"Starting {disk.stem}", flush=True)
            try:
                restart = run_vm(store, args, token, disk, command, env)
            except StartupFailure as exc:
                state = store.status()
                if args.smoke_test or (state["attempts"] >= 2 and not state["previous"]):
                    raise
                print(f"{exc}. Retrying boot.", flush=True)
                continue
            except (UpdateError, OSError, KeyboardInterrupt):
                store.cancel(token)
                raise
            if not restart:
                return
            print("Restarting REGIS", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "stage", "status", "boot"):
        command = commands.add_parser(name)
        command.add_argument("store", type=Path)
        if name == "init":
            command.add_argument("public_key", type=Path)
        elif name == "stage":
            command.add_argument("image", type=Path)
            command.add_argument("signature", type=Path)
        elif name == "boot":
            command.add_argument("home", type=Path)
            selection = command.add_mutually_exclusive_group()
            selection.add_argument("--previous", action="store_true")
            selection.add_argument("--menu", action="store_true")
            display = command.add_mutually_exclusive_group()
            display.add_argument("--headless", action="store_true")
            display.add_argument("--show-window", action="store_true",
                                 help="Show the desktop during a smoke test")
            command.add_argument("--microphone", action="store_true",
                                 help="Allow guest access to the host microphone for this launch")
            command.add_argument("--smoke-test", action="store_true")
            command.add_argument("--ollama", action=argparse.BooleanOptionalAction, default=False,
                                 help="Private Windows Ollama inference channel")
            command.add_argument("--cpus", type=int, choices=range(1,9), default=4)
            command.add_argument("--resolution", default="1152x720",
                                 help="Guest display size as WIDTHxHEIGHT (default: 1152x720)")
            command.add_argument("--timeout", type=int, default=180, help="Startup timeout in seconds")
            command.add_argument("--memory", type=int, default=4096, help="Guest RAM in MiB")
            command.add_argument("--kvm", action="store_true")

    args = parser.parse_args()
    store = Store(args.store)
    try:
        if args.command == "init":
            store.init(args.public_key)
        elif args.command == "stage":
            print(store.stage(args.image, args.signature))
        elif args.command == "status":
            print(json.dumps(store.status(), indent=2))
        else:
            boot(store, args)
    except (UpdateError, sqlite3.Error, OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"REGIS boot: {exc}\n")


if __name__ == "__main__":
    main()
