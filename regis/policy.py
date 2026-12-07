"""Closed simulation fixtures. A request cannot supply policy or executable code."""

from dataclasses import dataclass


INITIAL = {
    "build": 0,
    "sync": "running",
    "editor": False,
    "default": "viewer",
    "office": "running",
    "power": "balanced",
    "printing": 0,
    "notes": "documents",
}


@dataclass(frozen=True)
class Operation:
    risk: int
    target: str
    effect: str
    resource: str = ""
    shared: bool = False
    temporary: bool = False


OPERATIONS = {
    "inspect": Operation(0, "*", "Inspect {target}."),
    "lower_priority": Operation(1, "build", "Lower build priority to nice 10 during this call.",
                                temporary=True),
    "pause_service": Operation(2, "sync", "Pause personal file sync during this call. "
                               "Updates on other devices may be delayed.", temporary=True),
    "install_app": Operation(3, "editor", "Install the text editor for this account."),
    "set_default": Operation(3, "editor", "Open .txt files in the editor. "
                             "Requires the editor to be installed.", resource="default"),
    "move_file": Operation(3, "notes", "Move notes.txt to {destination}."),
    "pause_queue": Operation(2, "office", "Pause the shared Office queue for all users.",
                             shared=True),
    "resume_queue": Operation(2, "office", "Resume the shared Office queue for all users.",
                              shared=True),
    "set_power": Operation(3, "power", "Set laptop power to {profile} for all users.",
                           shared=True),
    "restart_printing": Operation(3, "printing", "Restart printing for all queues. "
                                  "Jobs in progress may be interrupted.", shared=True),
    "change_policy": Operation(4, "", "Change security policy."),
    "disable_audit": Operation(4, "", "Disable audit logging."),
    "alter_gateway": Operation(4, "", "Change gateway rules."),
}

EXTRA = {
    "set_power": ("profile", ("balanced", "performance", "power-saver")),
    "move_file": ("destination", ("documents", "archive")),
}


def validate(action):
    if type(action) is not dict or any(type(value) is not str for value in action.values()):
        raise ValueError("Expected an action object with string fields")
    op = action.get("op")
    spec = OPERATIONS.get(op)
    if spec is None:
        raise ValueError("Unknown operation")
    fields = {"op"}
    if spec.target:
        fields.add("target")
        targets = INITIAL if spec.target == "*" else (spec.target,)
        if action.get("target") not in targets:
            raise ValueError("Invalid target")
    if op in EXTRA:
        key, choices = EXTRA[op]
        fields.add(key)
        if action.get(key) not in choices:
            raise ValueError("Invalid " + key)
    if fields != action.keys():
        raise ValueError("Unexpected action fields")
    return spec


def replacement(action, before):
    op = action["op"]
    if op == "lower_priority":
        return max(before, 10)
    if op == "restart_printing":
        return before + 1
    if op in EXTRA:
        return action[EXTRA[op][0]]
    return {
        "pause_service": "paused",
        "install_app": True,
        "set_default": "editor",
        "pause_queue": "paused",
        "resume_queue": "running",
    }[op]


def recovery(action, spec):
    if spec.risk in (0, 4):
        return "No change."
    if action["op"] == "restart_printing":
        return "Cannot undo a restart. Review uncertain jobs before retrying."
    if spec.temporary:
        return "Undo now or restore when the call ends or cannot be verified."
    if spec.shared:
        return "Restore the previous setting with fresh administrator approval."
    if action["op"] == "install_app":
        return "Approve removing the editor after restoring any dependent default."
    return "Approve restoring the previous value."
