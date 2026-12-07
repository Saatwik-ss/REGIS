"""Explicit user review and execution of bounded Linux actions."""

import argparse
import json
import os
import sqlite3
import sys
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from . import app_actions, editor, file_actions, shared
from .gateway import _indices
from .policy import OPERATIONS, Operation
from . import agent


FIELDS = {
    "kernel_setting":{"key","value"}, "terminate_process":{"pid"}, "repair_terminal":set(),
    "shell": {"command"},
    "set_default": {"desktop"},
    "move_file": {"source", "destination"},
    "install_app": {"remote", "ref"}, "update_app": {"remote", "ref"},
    "remove_app": {"remote", "ref"},
    "pause_queue": {"queue"}, "resume_queue": {"queue"}, "restart_printing": set(),
    "set_power": {"profile"}, "lower_priority": {"unit"}, "pause_service": {"unit"},
}
RECOVERY = {
    "kernel_setting":"Changes memory reclamation until reboot. Review undo to restore the previous value.",
    "terminate_process":"SIGKILL discards unsaved work. Cannot be undone. Confirm the executable and PID.",
    "repair_terminal":"Replaces /usr/bin/foot with the image copy. Personal configuration stays intact.",
    "shell": "Runs /bin/sh in temporary guest scratch. No network, personal files or sudo. Scratch is discarded. Output is retained with the review.",
    "set_default": "Review switching back to the previous plain-text editor.",
    "move_file": "Review a move back if the file is unchanged and its previous path is free.",
    "install_app": "Review removal of the app. Shared runtimes may remain installed.",
    "remove_app": "Review reinstallation of the version available from the remote. User data is retained.",
    "update_app": "Review rollback if the remote still provides the previous commit.",
    "restart_printing": "Restart cannot be undone. Check affected jobs before retrying to avoid duplicate pages.",
}


def _permission(op):
    if op == "shell" or op in shared.ADMIN:
        return "inspect"
    return "install_app" if op in ("update_app", "remove_app") else op


def validate(action):
    if (type(action) is not dict or any(type(v) is not str or not v.isprintable()
                                         or len(v) > 4096 for v in action.values())):
        raise ValueError("Expected an action with printable string fields")
    op = action.get("op")
    if op not in FIELDS:
        raise ValueError("Unknown or prohibited action")
    fields = FIELDS[op] | {"op"}
    if op == "update_app" and "commit" in action:
        fields.add("commit")
    if fields != action.keys():
        raise ValueError("Unexpected or missing action fields")
    if op in shared.ADMIN:
        return Operation(3, "guest", shared.ADMIN[op], shared=True)
    if op == "shell":
        if not action["command"].strip() or len(action["command"]) > 1200:
            raise ValueError("Use a short, single-line command.")
        return Operation(3, "guest", "Run a sandboxed command")
    return OPERATIONS[_permission(op)]


def preview(action):
    spec = validate(action)
    try:
        if action["op"] == "shell":
            agent.require_guest()
            return dict(command=action["command"], seconds=30, cwd="/work")
        if spec.shared:
            return shared.preview(action)
        if action["op"] == "set_default":
            return editor.preview(action)
        if spec.temporary:
            from . import work
            return work.preview(action)
        if action["op"] == "move_file":
            return file_actions.preview(action)
        return app_actions.transaction(action)
    except Exception as exc:
        # Native bindings use several unrelated exception types.
        raise ValueError(f"Cannot preview {action['op']}: {exc}") from exc


def _guard(state, row):
    if row["action"]["op"] in shared.ADMIN:
        agent.require_guest()
        if not row.get("recovery_token") or agent.grant(state) != row["recovery_token"]:
            raise ValueError("Enable Guest recovery in Controls, then request a new review.")
    if "agent_grant" in row or row["action"]["op"] == "shell":
        agent.require_guest()
        if not state["permissions"]["inspect"] or state["grants"]["inspect"] != row.get("agent_grant", row["grant"]):
            raise ValueError("Guest tools permission changed")
    permission = _permission(row["action"]["op"])
    if state["stopped"] or state["epoch"] != row["epoch"]:
        raise ValueError("Emergency stop invalidated this request")
    if not state["permissions"][permission] or state["grants"][permission] != row["grant"]:
        raise ValueError("Permission denied or changed. Request fresh review.")


class Actions:
    def __init__(self, gateway):
        self.gateway = gateway
        self.db = gateway.db
        with gateway._transaction() as state:
            self.db.execute("""CREATE TABLE IF NOT EXISTS live_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL,
                modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS live_modified ON live_plans(modified)")
            gateway._prune(state)

    @contextmanager
    def _execution_lock(self):
        # Separate lock: slow external operations never hold the gateway lock.
        # SQLite releases this lock if the process exits during an operation.
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        if not path:
            raise ValueError("Live actions require a persistent gateway")
        with closing(sqlite3.connect(path + ".lock", timeout=0)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            yield

    def plans(self, limit=50):
        return [r[0] for r in self.db.execute(
            "SELECT id FROM live_plans ORDER BY id DESC LIMIT ?", (limit,))]

    def _load(self, plan, state):
        record = self.db.execute("SELECT data FROM live_plans WHERE id=?", (plan,)).fetchone()
        if record is None:
            raise ValueError("Unknown live plan")
        rows = json.loads(record[0])
        for row in rows:
            if row["state"] in ("pending", "approved") and row["epoch"] != state["epoch"]:
                row.update(state="interrupted", result="Emergency stop cleared unused approval")
        return rows

    def _save(self, plan, rows):
        self.db.execute("UPDATE live_plans SET data=?, modified=CURRENT_TIMESTAMP WHERE id=?",
                        (json.dumps(rows), plan))

    def _log(self, plan, row):
        self.gateway._log("live-" + row["state"], row["action"]["op"] + " · " +
                          (row["result"] or row["reason"]), plan, row)

    def _prepare(self, actions):
        if not isinstance(actions, list) or not 1 <= len(actions) <= 32:
            raise ValueError("Provide 1 to 32 actions")
        state = self.gateway._state()
        rows = []
        for i, action in enumerate(actions):
            spec = validate(action)
            op = action["op"]
            row = dict(index=i, action=action.copy(), risk=spec.risk, state="pending",
                       result="", decision="admin" if spec.shared else "ask",
                       reason="Fresh administrator authentication" if spec.shared else "Individual approval",
                       epoch=state["epoch"], grant=state["grants"][_permission(op)])
            if op in shared.ADMIN:
                row["recovery_token"] = agent.grant(state)
            _guard(state, row)
            rows.append(row)
        for row in rows:
            action = row["action"]
            op = action["op"]
            spec = validate(action)
            _guard(self.gateway._state(), row)
            details = preview(action)
            if op == "set_default" and not details["digest"]:
                installs = [prev["index"] for prev in rows[:row["index"]]
                            if prev["action"]["op"] == "install_app"
                            and prev["action"]["ref"].split("/")[1] + ".desktop" == action["desktop"]]
                if not installs:
                    raise ValueError("Install this editor first or add its installation before this step.")
                row["requires"] = installs[-1]
                row["reason"] += f" · Requires installation in step {installs[-1]+1}"
            recovery = RECOVERY.get(op, "Review restoration with fresh administrator approval.")
            if spec.temporary:
                recovery = "Restore automatically or use regis work restore " + action["unit"]
            if op == "move_file" and details["cross_device"]:
                row["staging"] = ".regis-" + uuid.uuid4().hex
                recovery += " On interruption, check both locations and " + row["staging"] + "."
            args = ", ".join(k + "=" + v for k, v in action.items() if k != "op")
            effect = op.replace("_", " ").capitalize() + (" · " + args if args else "")
            if op == "terminate_process":
                effect += " · " + details["executable"]
            if op == "kernel_setting":
                effect += " · current " + details["current"]
            row.update(effect=effect, preview=details, recovery=recovery)
        if len(json.dumps(rows)) > 2_000_000:
            raise ValueError("Preview is too large. Review fewer actions at a time.")
        return rows

    def _insert(self, rows, state):
        for row in rows:
            _guard(state, row)
        plan = self.db.execute("INSERT INTO live_plans(data) VALUES (?)",
                               (json.dumps(rows),)).lastrowid
        for row in rows:
            self._log(plan, row)
        return plan

    def propose(self, actions, agent_check=None):
        if agent_check:
            agent.require_guest()
            agent_check()
        rows = self._prepare(actions)
        with self.gateway._transaction() as state:
            if agent_check:
                agent_check()
                for row in rows:
                    row["agent_grant"] = state["grants"]["inspect"]
                    row["reason"] += " · Proposed by Qwen3 4B"
            self.gateway._prune(state)
            return self._insert(rows, state)

    def review(self, plan):
        state = self.gateway._state()
        rows = self._load(plan, state)
        for row in rows:
            if row["state"] in ("approved", "pending", "interrupted"):
                try:
                    _guard(state, row)
                except ValueError as exc:
                    row.update(decision="deny", reason=str(exc))
        return rows

    def approve(self, plan, indices):
        with self.gateway._transaction() as state:
            rows = self._load(plan, state)
            selected = _indices(indices, range(len(rows)))
            if any(r["state"] != "pending" for r in rows):
                raise ValueError("This review is closed")
            for row in rows:
                if row["index"] in selected and row.get("requires", row["index"]) in selected:
                    _guard(state, row)
                    row["state"] = "approved"
                else:
                    row["state"] = "skipped"
                self._log(plan, row)
            self._save(plan, rows)

    def _apply(self, row):
        def check():
            _guard(self.gateway._state(), row)

        check()
        action, expected = row["action"], row["preview"]
        if action["op"] == "shell":
            if preview(action) != expected:
                raise ValueError("Command changed")
            return agent.shell(action["command"], check)
        spec = validate(action)
        if spec.shared:
            return shared.execute(action, expected, check)
        if action["op"] == "set_default":
            return editor.apply(action, expected, check)
        if spec.temporary:
            from . import work
            return work.apply(self.gateway, action, expected, check)
        if action["op"] == "move_file":
            return file_actions.move(action, expected, row.get("staging"), check)
        return app_actions.transaction(action, expected, check)

    def _finish(self, plan, row, success):
        with self.gateway._transaction() as state:
            rows = self._load(plan, state)
            rows[row["index"]] = row
            if not success:
                for item in rows:
                    if item["state"] == "approved":
                        item.update(state="interrupted", result="Fresh review required")
            self._log(plan, row)
            self._save(plan, rows)

    def _recover(self, plan, row):
        """A crash between reservation and receipt must never replay a change."""
        row.update(state="uncertain", result="Execution interrupted. Verify actual effects before retrying.")
        if row["action"]["op"] == "move_file":
            action = row["action"]
            if not os.path.lexists(action["source"]) and os.path.lexists(action["destination"]):
                after = file_actions.identity(os.lstat(action["destination"]))
                if after[:4] == row["preview"]["file"][:4]:
                    row.update(state="done", result="Move verified after interruption", after=after)
        self._record_packages(row)
        self._finish(plan, row, success=False)

    def _record_packages(self, row):
        if "packages" not in row["preview"]:
            return
        try:
            observed = app_actions.observed(row["preview"])
        except Exception:
            row["result"] += " Installed package state is unavailable."
            return
        row["result"] += " " + ", ".join(f"{key}: {value}" for key, value in observed.items())
        if row["state"] == "uncertain" and all(v == "verified" for v in observed.values()):
            row.update(state="done", after=row["preview"])

    def step(self, plan):
        with self._execution_lock():
            with self.gateway._transaction() as state:
                rows = self._load(plan, state)
                row = next((r for r in rows if r["state"] not in ("skipped", "done")), None)
                if row is None:
                    return False
                interrupted = row["state"] == "running"
                if not interrupted:
                    if row["state"] != "approved":
                        raise ValueError("Individual approval required. Review unfinished steps.")
                    # Durably consume this approval before entering any external backend.
                    row.update(state="running")
                    self._save(plan, rows)
                    self._log(plan, row)
            if interrupted:
                self._recover(plan, row)
                raise ValueError("Interrupted execution. Review recorded results.")
            try:
                after = self._apply(row)
            except Exception as exc:
                row.update(state="failed", result=f"{exc}. Check current state for partial effects.")
                self._record_packages(row)
                self._finish(plan, row, success=False)
                raise ValueError(row["result"]) from exc
            result = "Verified"
            if row["action"]["op"] == "restart_printing":
                result = "Printing restarted. Check affected jobs before retrying to avoid duplicate pages."
            row.update(state="done", result=result, after=after)
            self._finish(plan, row, success=True)
            return True

    def execute(self, plan):
        while self.step(plan):
            pass
        return self.review(plan)

    def retry(self, plan):
        with self._execution_lock():
            rows = self._load(plan, self.gateway._state())
            for row in rows:
                if row["state"] == "running":
                    self._recover(plan, row)
            rows = self._load(plan, self.gateway._state())
            actions = [r["action"] for r in rows
                       if r["state"] in ("pending", "approved", "failed", "interrupted", "uncertain")]
            if not actions:
                raise ValueError("No remaining changes")
            fresh = self._prepare(actions)
            with self.gateway._transaction() as state:
                if rows != self._load(plan, state):
                    raise ValueError("Plan changed while preparing review")
                for row in rows:
                    if row["state"] in ("pending", "approved"):
                        row.update(state="interrupted", result="Replaced by fresh review")
                self._save(plan, rows)
                return self._insert(fresh, state)

    def undo(self, plan, index):
        rows = self.review(plan)
        _indices([index], range(len(rows)))
        row = rows[index]
        if row["state"] != "done":
            raise ValueError("Undo requires verified completion")
        action, before, after = row["action"], row["preview"], row["after"]
        op = action["op"]
        inverse = action.copy()
        if op == "kernel_setting":
            inverse["value"] = before["current"]
        elif op == "set_default":
            inverse["desktop"] = before["current"]
        elif op == "move_file":
            inverse.update(source=action["destination"], destination=action["source"])
        elif op == "set_power":
            inverse["profile"] = before["current"]
        elif op in ("pause_queue", "resume_queue"):
            paused = before["queues"][action["queue"]]["paused"]
            inverse["op"] = "pause_queue" if paused else "resume_queue"
        elif op in ("install_app", "remove_app", "update_app"):
            item = next(p for p in before["packages"] if p["ref"] == action["ref"])
            if op == "update_app":
                inverse["commit"] = item["previous"]
            else:
                inverse["op"] = "remove_app" if op == "install_app" else "install_app"
        else:
            raise ValueError(row["recovery"])
        fresh = self._prepare([inverse])
        current = fresh[0]["preview"]
        if op == "move_file":
            matches = current["file"] == after
        elif op in ("set_power", "set_default", "kernel_setting"):
            matches = current["current"] == after["current"]
        elif op in ("pause_queue", "resume_queue"):
            matches = (current["queues"][action["queue"]]["paused"]
                       == after["queues"][action["queue"]]["paused"])
        else:
            target = next(p for p in current["packages"] if p["ref"] == action["ref"])
            matches = target["previous"] == item["commit"]
        if not matches:
            raise ValueError("A newer change takes precedence")
        with self.gateway._transaction() as state:
            return self._insert(fresh, state)


def main():
    from .client import open_gateway
    from .__main__ import unique_keys

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plans")
    commands.add_parser("propose").add_argument("file", type=Path, help="JSON array of real changes")
    for name in ("approve", "review", "execute", "step", "retry", "undo"):
        command = commands.add_parser(name)
        command.add_argument("plan", type=int)
        if name == "approve":
            command.add_argument("indices", nargs="+", type=int)
        elif name == "undo":
            command.add_argument("index", type=int)
    args = parser.parse_args()
    try:
        with closing(open_gateway()) as gateway:
            actions = Actions(gateway)
            if args.command == "plans":
                print(json.dumps(actions.plans()))
                return 0
            if args.command == "propose":
                with args.file.open("rb") as source:
                    data = source.read(65537)
                if len(data) > 65536:
                    raise ValueError("Request exceeds 64 KiB")
                plan = actions.propose(json.loads(data, object_pairs_hook=unique_keys))
            else:
                plan = args.plan
                if args.command == "approve":
                    actions.approve(plan, args.indices)
                elif args.command == "retry":
                    plan = actions.retry(plan)
                elif args.command == "undo":
                    plan = actions.undo(plan, args.index)
                elif args.command in ("step", "execute"):
                    getattr(actions, args.command)(plan)
            print(json.dumps({"plan": plan, "steps": actions.review(plan)}, indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error, OverflowError, RecursionError) as error:
        print(f"REGIS actions: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
