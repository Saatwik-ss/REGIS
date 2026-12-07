"""A reproducible two-worker C build during the browser's local media test."""

from contextlib import closing, contextmanager
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
import time

from .actions import Actions
from .client import open_gateway
from . import call, work
from desktop.check_session import focused, press, wait_for, run_approved


def reviewed_adjustment(actions, plan):
    press("logo", "r")
    focused("org.regis.Assistant")
    time.sleep(.4)
    press("alt", "1")
    press("alt", "a")
    wait_for("priority approved", lambda: actions.review(plan)[0]["state"] == "approved")
    run_approved("org.regis.Assistant")
    wait_for("priority applied", lambda: actions.review(plan)[0]["state"] == "done")
    press("alt", "F4")
    focused("firefox-esr")


def check_recovery(gateway):
    name = f"recovery-{os.getpid()}"
    unit = f"regis-job-{name}.service"
    control = work.group(unit) / "cgroup.freeze"
    subprocess.run(["regis", "work", "run", "--background", name, "sleep", "60"], check=True)
    try:
        wait_for("personal service", control.exists)
        actions = Actions(gateway)
        plan = actions.propose([dict(op="pause_service", unit=unit)])
        actions.approve(plan, [0])
        actions.execute(plan)
        assert control.read_text().strip() == "1"
        subprocess.run(["systemctl", "--user", "restart", "regis-work"], check=True)
        time.sleep(.5)
        assert call.active() and control.read_text().strip() == "1"
        # Stop only the guest panel. Recovery and the browser must survive it.
        owner = subprocess.check_output([
            "busctl", "--user", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "GetConnectionUnixProcessID", "s", "org.regis.Shell"
        ], text=True)
        os.kill(int(owner.split()[1]), 15)
        time.sleep(.4)
        assert control.read_text().strip() == "1"
        start = time.monotonic()
        subprocess.run(["regis", "stop"], stdout=subprocess.DEVNULL, check=True)
        wait_for("emergency thaw", lambda: control.read_text().strip() == "0")
        elapsed = time.monotonic() - start
        print(f"Personal service restored in {elapsed:.3f}s")
        assert gateway.status()["stopped"]
        gateway.resume()
        assert elapsed <= 1.0, "Emergency recovery exceeded one second"
        subprocess.Popen([sys.executable, "/opt/regis/desktop/shell.py"], start_new_session=True)
        def panel():
            result = subprocess.run(["gdbus", "call", "--session", "--dest", "org.regis.Shell",
                "--object-path", "/org/regis/Shell", "--method", "org.gtk.Actions.Describe",
                "ready"], capture_output=True, timeout=3)
            return b"<true>" in result.stdout
        wait_for("panel recovered", panel)
    finally:
        work.restore(gateway, unit)
        subprocess.run(["systemctl", "--user", "stop", unit], check=True)


@contextmanager
def check_end():
    name = f"ending-{os.getpid()}"
    unit = f"regis-job-{name}.service"
    control = work.group(unit) / "cpu.weight"
    subprocess.run(["regis", "work", "run", "--background", name, "sleep", "100"], check=True)
    with closing(open_gateway()) as gateway:
        def adjust():
            actions = Actions(gateway)
            plan = actions.propose([dict(op="lower_priority", unit=unit)])
            assert control.read_text().strip() == "100"
            actions.approve(plan, [0])
            actions.execute(plan)
            assert control.read_text().strip() == "20"
        try:
            yield adjust
            wait_for("call-ended priority restoration", lambda: control.read_text().strip() == "100")
        finally:
            work.restore(gateway, unit)
            subprocess.run(["systemctl", "--user", "stop", unit], check=True)


def project(folder):
    count = 80
    for i in range(count):
        (folder / f"p{i}.c").write_text(f"int f{i}(void){{return {i};}}")
    declarations = "".join(f"int f{i}(void);\n" for i in range(count))
    expression = "+".join(f"f{i}()" for i in range(count))
    (folder / "main.c").write_text(declarations +
        f"int main(void){{return ({expression}) != {sum(range(count))};}}")
    (folder / "Makefile").write_text(
        "test: $(patsubst %.c,%.o,$(wildcard *.c))\n\t$(CC) -o result $^\n\t./result\n")


def trial(gateway, folder, lowered, name, live_id=None):
    actions = Actions(gateway)
    unit = f"regis-job-{name}.scope"
    control = work.group(unit) / "cpu.weight"
    # The parent owns the scope until recovery completes. All compiler
    # workers, including those created after approval, inherit its weight.
    child = subprocess.Popen(
        [sys.executable, "-P", "-m", "regis.work", "run", name, "sh", "-c",
         "read start || exit 1; " +
         ("for i in $(seq 1 20); do make -s -B -j2 test || exit 1; done" if live_id
          else "make -s -B -j2 test") + " && touch passed && read finish"],
        cwd=folder, stdin=subprocess.PIPE)
    passed = folder / "passed"
    passed.unlink(missing_ok=True)
    try:
        wait_for("build scope", control.exists)
        original = control.read_text().strip()
        if lowered:
            plan = actions.propose([dict(op="lower_priority", unit=unit)])
            if live_id:
                print(f"Open Review and decide whether to run review {plan} for {unit}.", flush=True)
                wait_for("manually approved change", lambda: actions.review(plan)[0]["state"] == "done",
                         timeout=120)
            else:
                reviewed_adjustment(actions, plan)
            assert control.read_text().strip() == "20"
        def stats():
            info = call.active()
            if not info or (live_id and (info["test"] or info["id"] != live_id)):
                raise RuntimeError("Call verification lost. Discard this run.")
            return info["stats"]
        before = stats()
        start = time.monotonic()
        child.stdin.write(b"go\n")
        child.stdin.flush()
        while not passed.exists():
            if child.poll() is not None or time.monotonic() - start > (300 if live_id else 20):
                raise RuntimeError("Build or test failed")
            if live_id:
                stats()
            time.sleep(.10 if live_id else .02)
        seconds = time.monotonic() - start
        after = stats()
        assert control.read_text().strip() == ("20" if lowered else original)
        if lowered:
            work.restore(gateway, unit)
            assert control.read_text().strip() == original
        delta = {key: after[key]-value if value is not None and after[key] is not None else None
                 for key, value in before.items()}
        child.communicate(b"exit\n", timeout=3)
        return dict(lowered=lowered, build_s=round(seconds, 3), **delta)
    finally:
        if live_id and lowered:
            work.restore(gateway, unit)
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)


def exercise(directory):
    if not call.active() or not call.active()["test"]:
        raise RuntimeError("The benchmark requires a verified loopback call.")
    from .assistant import BUNDLE, ask
    if BUNDLE.is_dir():
        suggestion = ask([dict(role="user", content="Lower build priority during my call.")])
        print("Local suggestion:", suggestion)
        assert suggestion["task"] == "lower_priority"
    with TemporaryDirectory() as tmp, closing(open_gateway()) as gateway:
        folder = Path(tmp)
        project(folder)
        for cmd in (["init", "-q"], ["add", "."],
                    ["-c", "user.name=REGIS", "-c", "user.email=test@example.invalid",
                     "commit", "-qm", "Initial project"]):
            subprocess.run(["git", *cmd], cwd=folder, check=True)
        results = []
        for i, lowered in enumerate([False, True, True, False]):
            results.append(trial(gateway, folder, lowered, f"test-{os.getpid()}-{i}"))
        (directory / "build.json").write_text(json.dumps(results, indent=2))
        print("Build and call:", json.dumps(results))
        check_recovery(gateway)


def live():
    import secrets
    info = call.active()
    if not info or info["test"]:
        raise SystemExit("Start a verified two-way REGIS Call before running this benchmark.")
    print("Four builds, two workers, 20 passes each. No changes are approved automatically.")
    with TemporaryDirectory() as tmp, closing(open_gateway()) as gateway:
        project(Path(tmp))
        for lower in (False, True, True, False):
            name = "measure-" + secrets.token_hex(6)
            print(json.dumps(trial(gateway, Path(tmp), lower, name, info["id"])), flush=True)


if __name__ == "__main__":
    live()
