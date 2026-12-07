"""Bounded, reversible controls for explicitly named personal jobs on cgroup v2."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from .call import active
from .client import open_gateway


CONTROLS = {"lower_priority": ("cpu.weight", "20", 1),
            "pause_service": ("cgroup.freeze", "1", 2)}
NAME = re.compile(r"regis-job-[a-z0-9-]{1,40}\.(service|scope)")


def group(unit):
    if not NAME.fullmatch(unit):
        raise ValueError("Choose a personal job started with regis work run.")
    uid = os.getuid()
    return Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/app.slice") / unit


def jobs():
    root = group("regis-job-build.scope").parent
    return sorted(p.name for p in root.glob("regis-job-*") if NAME.fullmatch(p.name))


def preview(action):
    call = active()
    if call is None:
        raise ValueError("REGIS Call must have verified audio and video.")
    unit, op = action["unit"], action["op"]
    if op == "pause_service" and not unit.endswith(".service"):
        raise ValueError("Pausing is limited to named background services.")
    filename, after, _ = CONTROLS[op]
    directory = group(unit)
    control = directory / filename
    if not os.access(control, os.W_OK):
        raise ValueError("Job is unavailable or its controller is not delegated.")
    before = control.read_text().strip()
    if before == after or (op == "lower_priority" and int(before) < int(after)):
        raise ValueError("Job already has this adjustment or a lower weight.")
    return dict(unit=unit, control=filename, before=before, after=after,
                inode=directory.stat().st_ino, call=call["id"], test=call["test"],
                boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip())


def setup(gateway):
    gateway.db.execute("CREATE TABLE IF NOT EXISTS adjustments(unit TEXT PRIMARY KEY, data TEXT)")
    gateway.db.execute("""CREATE TABLE IF NOT EXISTS work_rules(
        unit TEXT PRIMARY KEY, op TEXT, epoch INTEGER, grant_version INTEGER, last_call TEXT)""")


def rules(gateway):
    setup(gateway)
    state = gateway._state()
    return [dict(row, enabled=not state["stopped"] and row["epoch"] == state["epoch"]
                 and row["grant_version"] == state["grants"][row["op"]]
                 and state["permissions"][row["op"]])
            for row in gateway.db.execute("SELECT * FROM work_rules")]


def save_rule(gateway, unit, op):
    group(unit)
    if op not in CONTROLS or (op == "pause_service" and not unit.endswith(".service")):
        raise ValueError("Ineligible action")
    setup(gateway)
    with gateway._transaction() as state:
        if state["stopped"] or not state["permissions"][op]:
            raise ValueError("Action is disabled")
        gateway.db.execute("INSERT OR REPLACE INTO work_rules VALUES(?,?,?,?,NULL)",
                           (unit, op, state["epoch"], state["grants"][op]))
        gateway._log("work-rule", f"{unit}: {op} during verified REGIS calls")


def forget(gateway, unit):
    setup(gateway)
    with gateway._transaction():
        gateway.db.execute("DELETE FROM work_rules WHERE unit=?", (unit,))
        gateway._log("work-rule", f"Removed rule for {unit}")
    restore(gateway, unit)


def _write(path, value):
    path.write_text(value + "\n")
    if path.read_text().strip() != value:
        raise OSError("Kernel did not confirm the requested setting")


def apply(gateway, action, expected, check):
    setup(gateway)
    unit, op = action["unit"], action["op"]
    if subprocess.run(["systemctl", "--user", "is-active", "--quiet", "regis-work"],
                      timeout=3).returncode:
        raise ValueError("Recovery service is unavailable")
    # Commit the inverse before touching a kernel control. The monitor also
    # recovers an interrupted write using the actual value and job identity.
    with gateway._transaction() as state:
        check()
        if expected != preview(action):
            raise ValueError("Job or call changed. Review again.")
        record = dict(expected, op=op, epoch=state["epoch"], grant=state["grants"][op],
                      deadline=time.monotonic()+3600, started=time.monotonic())
        gateway.db.execute("INSERT INTO adjustments VALUES(?,?)", (unit, json.dumps(record)))
        gateway.db.execute("UPDATE work_rules SET last_call=? WHERE unit=?", (expected["call"], unit))
        gateway._log("work-start", f"{unit}: {op} during verified call",
                     row={"index": 0, "risk": CONTROLS[op][2]})
    with gateway._transaction():
        check()
        saved = gateway.db.execute("SELECT data FROM adjustments WHERE unit=?", (unit,)).fetchone()
        if not saved or json.loads(saved[0]) != record or preview(action) != expected:
            raise ValueError("Adjustment expired before execution")
        _write(group(unit) / expected["control"], expected["after"])
        gateway._log("work-applied", f"{unit}: {expected['before']} → {expected['after']}")
    return expected


def restore(gateway, unit, automatic=False):
    with gateway._transaction() as state:
        row = gateway.db.execute("SELECT data FROM adjustments WHERE unit=?", (unit,)).fetchone()
        if not row:
            return
        item = json.loads(row[0])
        directory = group(unit)
        op = item["op"]
        path = directory / CONTROLS[op][0]
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if boot != item["boot"] or not path.exists() or directory.stat().st_ino != item["inode"]:
            reason = "Job ended"
        elif path.read_text().strip() != item["after"]:
            if automatic and time.monotonic() - item["started"] < 0.5:
                return
            reason = "Preserved current setting"
        elif (automatic and (active() or {}).get("id") == item["call"]
              and not state["stopped"] and state["permissions"][op]
              and item["epoch"] == state["epoch"] and state["grants"][op] == item["grant"]
              and time.monotonic() < item["deadline"]):
            return
        else:
            _write(path, item["before"])
            reason = f"Restored {item['control']} to {item['before']}"
        gateway._log("work-end", f"{unit}: {reason}")
        gateway.db.execute("DELETE FROM adjustments WHERE unit=?", (unit,))


def monitor(gateway):
    while True:
        for row in gateway.db.execute("SELECT unit FROM adjustments").fetchall():
            try:
                restore(gateway, row[0], automatic=True)
            except OSError as exc:
                print(exc, file=sys.stderr)
        call = active()
        if call and not call["test"]:
            for rule in rules(gateway):
                if not rule["enabled"] or rule["last_call"] == call["id"]:
                    continue
                action = {"op": rule["op"], "unit": rule["unit"]}

                def check():
                    if not any(r["enabled"] and r["unit"] == rule["unit"]
                               and r["op"] == rule["op"] and r["epoch"] == rule["epoch"]
                               and r["grant_version"] == rule["grant_version"] for r in rules(gateway)):
                        raise ValueError("Rule changed")

                try:
                    details = preview(action)
                    if details["call"] == call["id"]:
                        apply(gateway, action, details, check)
                except (ValueError, OSError, sqlite3.IntegrityError):
                    continue
        time.sleep(0.2)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    job = commands.add_parser("run")
    job.add_argument("--background", action="store_true")
    job.add_argument("name")
    job.add_argument("argv", nargs=argparse.REMAINDER)
    for name in ("monitor", "status"):
        commands.add_parser(name)
    for name in ("restore", "rule", "forget"):
        parser = commands.add_parser(name)
        parser.add_argument("unit")
        if name == "rule":
            parser.add_argument("op", choices=CONTROLS)
    args = cli.parse_args()
    try:
        if args.command == "run":
            unit = "regis-job-" + args.name + (".service" if args.background else ".scope")
            group(unit)
            if not args.argv:
                cli.error("Enter the command to run.")
            mode = "--same-dir" if args.background else "--scope"
            os.execvp("systemd-run", ["systemd-run", "--user", "--collect", "--slice=app.slice",
                      "-p", "CPUWeight=100", "--unit=" + unit, mode, "--", *args.argv])
        with closing(open_gateway()) as gateway:
            setup(gateway)
            match args.command:
                case "monitor": monitor(gateway)
                case "restore": restore(gateway, args.unit)
                case "rule": save_rule(gateway, args.unit, args.op)
                case "forget": forget(gateway, args.unit)
                case "status": print(json.dumps(dict(jobs=jobs(), call=active(), rules=rules(gateway))))
    except (ValueError, OSError, sqlite3.Error) as exc:
        cli.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
