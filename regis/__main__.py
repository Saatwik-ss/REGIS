"""Command-line client for simulated actions. No model or desktop is required."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .client import SCENARIOS, open_gateway


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, help="Use a separate simulation database")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("status", "stop", "plans", "audit"):
        commands.add_parser(name)
    propose = commands.add_parser("propose")
    source = propose.add_mutually_exclusive_group(required=True)
    source.add_argument("--scenario", choices=SCENARIOS)
    source.add_argument("--file", type=Path, help="JSON array of structured actions")
    for name in ("review", "approve", "execute", "step", "retry", "undo"):
        command = commands.add_parser(name)
        command.add_argument("plan", type=int)
        if name in ("approve", "undo"):
            command.add_argument("--admin", action="store_true",
                                 help="Simulate administrator consent for this request")
        if name == "approve":
            command.add_argument("indices", nargs="+", type=int,
                                 help="Zero-based indices from review. Other steps are skipped.")
        if name == "undo":
            command.add_argument("index", type=int, help="Approve reversal of this step")
    commands.add_parser("resume").add_argument("rules", nargs="*", type=int)
    commands.add_parser("call").add_argument("state", choices=("active", "ended", "unknown"))
    commands.add_parser("add-rule").add_argument("target", choices=("build", "sync"))
    commands.add_parser("remove-rule").add_argument("rule", type=int)
    permission = commands.add_parser("permission")
    permission.add_argument("operation")
    permission.add_argument("state", choices=("allow", "deny"))
    commands.add_parser("retention").add_argument("days", type=int)
    return cli


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def dispatch(gateway, args):
    match args.command:
        case "propose":
            if args.file:
                with args.file.open("rb") as source:
                    data = source.read(65537)
                if len(data) > 65536:
                    raise ValueError("Request exceeds 64 KiB")
                actions = json.loads(data, object_pairs_hook=unique_keys)
            else:
                actions = SCENARIOS[args.scenario][1]
            plan = gateway.propose(actions)
            return {"plan": plan, "steps": gateway.review(plan)}
        case "plans":
            return gateway.plans()
        case "review":
            return gateway.review(args.plan)
        case "approve":
            gateway.approve(args.plan, args.indices, admin=args.admin)
            return gateway.review(args.plan)
        case "execute":
            return gateway.execute(args.plan)
        case "step":
            gateway.step(args.plan)
            return gateway.review(args.plan)
        case "retry":
            plan = gateway.retry(args.plan)
            return {"plan": plan, "steps": gateway.review(plan)}
        case "undo":
            gateway.undo(args.plan, args.index, admin=args.admin)
            return gateway.review(args.plan)
        case "stop":
            gateway.stop()
        case "resume":
            gateway.resume(args.rules)
        case "call":
            gateway.set_call(args.state == "active")
        case "add-rule":
            action = next(a for a in SCENARIOS["call"][1] if a["target"] == args.target)
            gateway.add_rule(action)
        case "remove-rule":
            gateway.remove_rule(args.rule)
        case "permission":
            gateway.set_permission(args.operation, args.state == "allow")
        case "retention":
            gateway.set_retention(args.days)
        case "audit":
            return gateway.audit()
    return gateway.status()


def main():
    args = parser().parse_args()
    try:
        with closing(open_gateway(args.db)) as gateway:
            print(json.dumps(dispatch(gateway, args), indent=2))
    except (ValueError, OSError, OverflowError, RecursionError, sqlite3.Error) as exc:
        print(f"REGIS simulation: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
