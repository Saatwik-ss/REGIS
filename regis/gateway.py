"""Durable policy simulator. Only propose() accepts untrusted action data.

All other methods model trusted user controls or fixture signals. Effects,
approval consumption and audit records commit in one local transaction per
step. No adapter here touches real services, processes, files or packages.
"""

import json
import sqlite3
from contextlib import contextmanager

from .policy import INITIAL, OPERATIONS, recovery, replacement, validate


def _initial_state():
    permissions = {op: True for op, spec in OPERATIONS.items() if spec.risk < 4}
    return dict(stopped=False, epoch=0, call_active=False, call_id=0,
                retention_days=30, permissions=permissions, resources=INITIAL.copy(),
                versions=dict.fromkeys(INITIAL, 0), grants=dict.fromkeys(permissions, 0),
                rules=[], next_rule=1, temporary={})


def _indices(items, choices):
    if not isinstance(items, (tuple, list)):
        raise ValueError("Expected a list of selections")
    if any(type(i) is not int or i not in choices for i in items):
        raise ValueError("Unknown selection")
    if len(set(items)) != len(items):
        raise ValueError("Duplicate selection")
    return set(items)


class Gateway:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=0.5)
        self.db.row_factory = sqlite3.Row
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0 and not self.db.execute("SELECT 1 FROM sqlite_master").fetchone():
                    self.db.execute("CREATE TABLE settings (data TEXT NOT NULL)")
                    self.db.execute("INSERT INTO settings VALUES (?)", (json.dumps(_initial_state()),))
                    self.db.execute("""CREATE TABLE plans (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)""")
                    self.db.execute("""CREATE TABLE audit (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
                        plan_id INTEGER, step INTEGER, event TEXT, reason TEXT, risk INTEGER)""")
                    self.db.execute("CREATE INDEX audit_time ON audit(timestamp)")
                    self.db.execute("PRAGMA user_version = 1")
                state = self._state()
                if state["stopped"] and state["temporary"]:
                    self._end_adjustments(state)
                    self.db.execute("UPDATE settings SET data=?", (json.dumps(state),))
        except Exception:
            self.close()
            raise

    def close(self):
        self.db.close()

    def _state(self):
        if self.db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("Unsupported gateway state version")
        rows = self.db.execute("SELECT data FROM settings").fetchall()
        if len(rows) != 1:
            raise ValueError("Missing or ambiguous gateway state")
        state = json.loads(rows[0][0])
        expected = _initial_state()
        if not isinstance(state, dict) or state.keys() != expected.keys():
            raise ValueError("Invalid gateway state")
        for key, default in expected.items():
            if type(state[key]) is not type(default):
                raise ValueError("Invalid " + key)
            if isinstance(default, dict) and default:
                if state[key].keys() != default.keys():
                    raise ValueError("Invalid " + key)
                if any(type(state[key][k]) is not type(v) for k, v in default.items()):
                    raise ValueError("Invalid " + key)
        return state

    @contextmanager
    def _transaction(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            state = self._state()
            yield state
            self.db.execute("UPDATE settings SET data=?", (json.dumps(state),))

    def status(self):
        state = self._state()
        return {k: state[k] for k in ("stopped", "call_active", "permissions",
                                       "rules", "retention_days", "resources")}

    def _log(self, event, reason, plan_id=None, row=None):
        self.db.execute(
            "INSERT INTO audit(plan_id,step,event,reason,risk) VALUES (?,?,?,?,?)",
            (plan_id, row["index"] if row else None, event, reason,
             row["risk"] if row else None))

    def _prune(self, state):
        cutoff = (f"-{state['retention_days']} days",)
        self.db.execute("DELETE FROM audit WHERE timestamp < datetime('now', ?)", cutoff)
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='live_plans'").fetchone():
            self.db.execute("DELETE FROM live_plans WHERE modified < datetime('now', ?)", cutoff)

    def audit(self, limit=100):
        with self._transaction() as state:
            self._prune(state)
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]

    def set_retention(self, days):
        if type(days) is not int or not 1 <= days <= 3650:
            raise ValueError("Audit retention must be 1 to 3650 days")
        with self._transaction() as state:
            state["retention_days"] = days
            self._prune(state)
            self._log("retention", f"Audit retention set to {days} days")

    def plans(self, limit=50):
        return [r[0] for r in self.db.execute(
            "SELECT id FROM plans ORDER BY id DESC LIMIT ?", (limit,))]

    def _load(self, plan_id, state):
        record = self.db.execute("SELECT data FROM plans WHERE id=?", (plan_id,)).fetchone()
        if record is None:
            raise ValueError("Unknown plan")
        rows = json.loads(record[0])
        for row in rows:
            if row["epoch"] != state["epoch"] and row["state"] in ("pending", "approved"):
                row.update(state="interrupted", result="Emergency stop cleared approval")
        return rows

    def _save(self, plan_id, rows):
        self.db.execute("UPDATE plans SET data=? WHERE id=?", (json.dumps(rows), plan_id))

    def _decision(self, row, state):
        action = row["action"]
        op = action["op"]
        spec = validate(action)
        if spec.risk == 4:
            return "deny", "Prohibited by policy"
        if state["stopped"]:
            return "deny", "Emergency stop is active"
        if row["state"] in ("failed", "interrupted"):
            return "deny", "Fresh review required"
        if not state["permissions"][op]:
            return "deny", "Permission revoked"
        if row["grant"] != state["grants"][op]:
            return "deny", "Permission changed. Request fresh review."
        if spec.temporary and (not state["call_active"] or state["call_id"] != row["call_id"]):
            return "deny", "Requires the same verified active call"
        if spec.risk and row["version"] != state["versions"][row["resource"]]:
            return "deny", "Resource changed. Request fresh review."
        if spec.shared:
            return "admin", "Shared control requires fresh administrator approval"
        if row["fresh"]:
            return "ask", "Interrupted request requires fresh approval"
        if spec.risk == 0:
            return "auto", "Read permission granted"
        if spec.temporary:
            for rule in state["rules"]:
                if rule["enabled"] is True and rule["action"] == action:
                    return "auto", f"Verified call matches rule {rule['id']}"
        return "ask", "Individual approval required"

    def _create(self, actions, state, fresh=False):
        if state["stopped"]:
            raise ValueError("Emergency stop is active")
        if type(actions) is not list or not 1 <= len(actions) <= 32:
            raise ValueError("Expected 1 to 32 actions")
        rows = []
        writes = set()
        for index, action in enumerate(actions):
            spec = validate(action)
            resource = spec.resource or action.get("target")
            effect = spec.effect.format(**action)
            if 0 < spec.risk < 4:
                if resource in writes:
                    raise ValueError("Review changes to the same resource in separate plans")
                writes.add(resource)
                value = state["resources"][resource]
                if resource == "editor":
                    effect += " Already installed." if value else " This is a new installation."
                elif resource == "build":
                    effect += f" Current nice value: {value}."
                elif resource != "printing":
                    effect += f" Current setting: {value}."
            row = dict(index=index, action=action.copy(), resource=resource,
                       risk=spec.risk, effect=effect, recovery=recovery(action, spec),
                       version=state["versions"].get(resource), epoch=state["epoch"],
                       grant=state["grants"].get(action["op"]), call_id=state["call_id"],
                       fresh=fresh, state="pending", result="")
            row["decision"], row["reason"] = self._decision(row, state)
            rows.append(row)
        plan_id = self.db.execute("INSERT INTO plans(data) VALUES (?)",
                                  (json.dumps(rows),)).lastrowid
        for row in rows:
            self._log("denied" if row["decision"] == "deny" else "proposed",
                      row["effect"] + " " + row["reason"], plan_id, row)
        return plan_id

    def propose(self, actions):
        with self._transaction() as state:
            self._prune(state)
            try:
                return self._create(actions, state)
            except ValueError as exc:
                error = str(exc)
                self._log("rejected", error)
        raise ValueError(error)

    def retry(self, plan_id):
        with self._transaction() as state:
            rows = self._load(plan_id, state)
            remaining = [r["action"] for r in rows
                         if r["state"] in ("failed", "interrupted", "pending")]
            if not remaining:
                raise ValueError("No unfinished steps to review")
            for row in rows:
                if row["state"] == "pending":
                    row.update(state="interrupted", result="Replaced by fresh review")
            self._save(plan_id, rows)
            new_id = self._create(remaining, state, fresh=True)
            self._log("retry", f"Fresh review of plan {plan_id}", new_id)
            return new_id

    def review(self, plan_id):
        with self.db:
            self.db.execute("BEGIN")
            state = self._state()
            rows = self._load(plan_id, state)
            for row in rows:
                if row["state"] in ("pending", "approved", "failed", "interrupted"):
                    row["decision"], row["reason"] = self._decision(row, state)
            fields = ("index", "action", "risk", "effect", "recovery", "decision",
                      "reason", "state", "result")
            return [{k: row[k] for k in fields} for row in rows]

    def _approve(self, plan_id, rows, state, selected, admin=False, automatic=False):
        if state["stopped"] or any(r["state"] != "pending" for r in rows):
            raise ValueError("Plan is closed for approval")
        editor_ready = state["resources"]["editor"]
        for row in rows:
            op = row["action"]["op"]
            if row["index"] not in selected:
                row.update(state="skipped", result="Skipped by user")
            else:
                decision, reason = self._decision(row, state)
                if decision == "deny" or (decision == "admin" and admin is not True):
                    raise ValueError(reason)
                if automatic and decision != "auto":
                    raise ValueError(reason)
                if op == "set_default" and not editor_ready:
                    row.update(state="skipped", result="Editor unavailable")
                else:
                    row.update(state="approved", decision=decision, reason=reason)
                    if op == "install_app":
                        editor_ready = True
            self._log(row["state"], row["result"] or row["reason"], plan_id, row)
        self._save(plan_id, rows)

    def approve(self, plan_id, indices, admin=False):
        with self._transaction() as state:
            rows = self._load(plan_id, state)
            self._approve(plan_id, rows, state, _indices(indices, range(len(rows))), admin)

    @staticmethod
    def _write(state, resource, value):
        state["resources"][resource] = value
        state["versions"][resource] += 1

    def _apply(self, plan_id, row, state):
        action = row["action"]
        decision, reason = self._decision(row, state)
        if decision == "deny":
            raise ValueError(reason)
        if row["decision"] == "auto" and (decision != "auto" or reason != row["reason"]):
            raise ValueError("Automatic permission changed")
        if decision == "admin" and row["decision"] != "admin":
            raise ValueError(reason)
        if action["op"] == "set_default" and not state["resources"]["editor"]:
            raise ValueError("Required editor is no longer installed")
        resource = row["resource"]
        before = state["resources"][resource]
        if action["op"] == "inspect":
            return f"{resource}: {before}"
        value = replacement(action, before)
        if value == before:
            return "Already in the requested state"
        row["before"] = before
        self._write(state, resource, value)
        if OPERATIONS[action["op"]].temporary:
            state["temporary"][resource] = [plan_id, row["index"]]
        return f"{resource}: {before} -> {value}"

    def step(self, plan_id):
        """Commit at most one step. Return False if all work finished."""
        error = None
        with self._transaction() as state:
            rows = self._load(plan_id, state)
            if any(r["state"] in ("failed", "interrupted") for r in rows):
                raise ValueError("Fresh review required")
            if rows[0]["state"] == "pending":
                self._approve(plan_id, rows, state, range(len(rows)), automatic=True)
            row = next((r for r in rows if r["state"] == "approved"), None)
            if row is None:
                return False
            try:
                result = self._apply(plan_id, row, state)
                row.update(state="done", result=result)
            except ValueError as exc:
                error = exc
                row.update(state="failed", result=str(error))
            try:
                self._log(row["state"], row["result"], plan_id, row)
            except sqlite3.Error as exc:
                if not self.db.in_transaction:
                    raise
                # Effects are still in memory. Discard them and invalidate the
                # approvals if the store can still record the failed plan.
                error = exc
                state.update(self._state())
                row.pop("before", None)
                row.update(state="failed", result="Audit write failed. No change applied.")
            if error:
                for other in rows:
                    if other["state"] == "approved":
                        other.update(state="interrupted", result="Fresh review required")
            self._save(plan_id, rows)
        if error:
            raise error
        return True

    def execute(self, plan_id):
        while self.step(plan_id):
            pass
        return self.review(plan_id)

    def _restore(self, state, plan_id, index, admin=False, automatic=False):
        rows = self._load(plan_id, state)
        _indices([index], range(len(rows)))
        row = rows[index]
        op = row["action"]["op"]
        spec = validate(row["action"])
        resource = row["resource"]
        if automatic and not spec.temporary:
            raise ValueError("Invalid temporary adjustment")
        if row["state"] != "done" or "before" not in row or op == "restart_printing":
            raise ValueError("No reversible change")
        if spec.shared and admin is not True:
            raise ValueError("Fresh administrator approval required")
        if op == "install_app" and state["resources"]["default"] == "editor":
            raise ValueError("Restore the dependent .txt default first")
        if state["versions"][resource] != row["version"] + 1:
            if not automatic:
                raise ValueError("Newer value takes precedence")
            result = f"Preserved newer {resource} setting"
            event = "preserved"
        else:
            self._write(state, resource, row["before"])
            result = f"Restored {resource} to {row['before']}"
            row["state"] = "undone"
            event = "restored"
        state["temporary"].pop(resource, None)
        row["result"] = result
        self._log(event, result, plan_id, row)
        self._save(plan_id, rows)

    def undo(self, plan_id, index, admin=False):
        """A trusted user explicitly requests this one reversal."""
        with self._transaction() as state:
            if state["stopped"]:
                raise ValueError("Lift the stop before requesting undo")
            row = self._load(plan_id, state)
            _indices([index], range(len(row)))
            if not state["permissions"].get(row[index]["action"]["op"]):
                raise ValueError("Permission revoked")
            self._restore(state, plan_id, index, admin)

    def _end_adjustments(self, state):
        for plan_id, index in list(state["temporary"].values()):
            self._restore(state, plan_id, index, automatic=True)

    def set_call(self, active):
        """False also represents lost verification of the simulated call."""
        if type(active) is not bool:
            raise ValueError("Expected a boolean call signal")
        with self._transaction() as state:
            if active != state["call_active"]:
                state["call_id"] += 1
                state["call_active"] = active
                self._log("call", "Verified" if active else "Ended or unverified")
            if not active:
                self._end_adjustments(state)

    def manual_override(self, target, value):
        """Simulate a conventional user control outside AI policy."""
        if target == "build":
            if type(value) is not int or not -20 <= value <= 19:
                raise ValueError("Expected a nice value between -20 and 19")
        elif target != "sync" or value not in ("running", "paused"):
            raise ValueError("Invalid manual setting")
        with self._transaction() as state:
            self._write(state, target, value)
            self._log("manual", f"{target} set to {value}")
            if target in state["temporary"]:
                self._restore(state, *state["temporary"][target], automatic=True)

    def stop(self):
        # Commit the stop first. The epoch invalidates all unused approvals
        # in constant time, even if restoration fails or the process exits.
        with self._transaction() as state:
            state["stopped"] = True
            state["epoch"] += 1
            for rule in state["rules"]:
                rule["enabled"] = False
        with self._transaction() as state:
            if state["stopped"]:
                self._log("stop", "Actions blocked and unused approvals invalidated")
                self._end_adjustments(state)

    def resume(self, rule_ids=()):
        with self._transaction() as state:
            if not state["stopped"]:
                raise ValueError("Emergency stop is already lifted")
            selected = _indices(rule_ids, {r["id"] for r in state["rules"]})
            self._end_adjustments(state)
            for rule in state["rules"]:
                rule["enabled"] = rule["id"] in selected
            state["stopped"] = False
            self._log("resume", f"Enabled rules: {sorted(selected)}")

    def set_permission(self, op, enabled):
        with self._transaction() as state:
            if op not in state["permissions"] or type(enabled) is not bool:
                raise ValueError("Invalid permission")
            if enabled != state["permissions"][op]:
                state["permissions"][op] = enabled
                state["grants"][op] += 1
                self._log("permission", f"{op}: {enabled}")
            if not enabled:
                for rule in state["rules"]:
                    if rule["action"]["op"] == op:
                        rule["enabled"] = False
                spec = OPERATIONS[op]
                if spec.temporary and spec.target in state["temporary"]:
                    self._restore(state, *state["temporary"][spec.target], automatic=True)

    def add_rule(self, action):
        spec = validate(action)
        if not spec.temporary:
            raise ValueError("Only personal temporary actions are eligible")
        with self._transaction() as state:
            if state["stopped"] or not state["permissions"][action["op"]]:
                raise ValueError("Action is disabled")
            rule = next((r for r in state["rules"] if r["action"] == action), None)
            if rule is None:
                rule = dict(id=state["next_rule"], action=action.copy())
                state["next_rule"] += 1
                state["rules"].append(rule)
            rule["enabled"] = True
            self._log("rule", f"Enabled rule {rule['id']} for {action['op']} during verified calls")
            return rule["id"]

    def remove_rule(self, rule_id):
        with self._transaction() as state:
            rule = next((r for r in state["rules"] if r["id"] == rule_id), None)
            if rule is None:
                raise ValueError("Unknown rule")
            state["rules"].remove(rule)
            self._log("rule", f"Removed rule {rule_id}")
