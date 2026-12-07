import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from regis import file_actions, shared
from regis.actions import Actions
from regis.gateway import Gateway


class ActionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.gateway = Gateway(self.root / "state.db")
        self.addCleanup(self.gateway.close)
        self.actions = Actions(self.gateway)
        self.source = self.root / "a.txt"
        self.target = self.root / "b.txt"
        self.source.write_bytes(b"original")
        self.move = dict(op="move_file", source=str(self.source), destination=str(self.target))

    def perform(self, plan):
        self.actions.approve(plan, [0])
        self.actions.execute(plan)

    def test_move_and_reviewed_undo(self):
        plan = self.actions.propose([self.move])
        with self.assertRaises(ValueError):
            self.actions.execute(plan)
        self.perform(plan)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.target.read_bytes(), b"original")
        inverse = self.actions.undo(plan, 0)
        with self.assertRaises(ValueError):
            self.actions.execute(inverse)
        self.perform(inverse)
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertTrue(any(r["event"] == "live-done" for r in self.gateway.audit()))

    def test_changed_file_and_new_destination(self):
        plan = self.actions.propose([self.move])
        self.source.write_bytes(b"new")
        with self.assertRaises(ValueError):
            self.perform(plan)
        plan = self.actions.retry(plan)
        self.target.write_bytes(b"do not overwrite")
        with self.assertRaises(ValueError):
            self.perform(plan)
        self.assertEqual(self.target.read_bytes(), b"do not overwrite")
        self.assertEqual(self.source.read_bytes(), b"new")

    def test_forbidden_paths_and_authority_fields(self):
        for action in [{**self.move, "admin": "yes"}, {"op": "disable_audit"},
                       {**self.move, "destination": "../config"},
                       {**self.move, "destination": str(self.root / ".profile")}]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.actions.propose([action])

    def test_stale_after_stop_or_permission_change(self):
        plan = self.actions.propose([self.move])
        self.actions.approve(plan, [0])
        self.gateway.stop()
        self.gateway.resume()
        with self.assertRaises(ValueError):
            self.actions.execute(plan)
        fresh = self.actions.retry(plan)
        self.actions.approve(fresh, [0])
        self.gateway.set_permission("move_file", False)
        self.gateway.set_permission("move_file", True)
        with self.assertRaises(ValueError):
            self.actions.execute(fresh)
        self.assertTrue(self.source.exists())

    def test_interrupted_receipt_is_reconciled_and_remaining_work_needs_review(self):
        second = self.root / "second"
        second.write_bytes(b"two")
        plan = self.actions.propose([self.move, dict(op="move_file", source=str(second),
                                                     destination=str(self.root / "third"))])
        self.actions.approve(plan, [0, 1])
        with patch.object(self.actions, "_finish", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.actions.step(plan)
        fresh = self.actions.retry(plan)
        self.assertEqual(self.actions.review(plan)[0]["state"], "done")
        self.assertEqual(len(self.actions.review(fresh)), 1)
        self.assertEqual(self.actions.review(fresh)[0]["state"], "pending")

    @unittest.skipUnless(Path("/dev/shm").is_dir(), "Requires two filesystems")
    def test_cross_device_copy_and_restore(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
            if self.root.stat().st_dev == Path(tmp).stat().st_dev:
                self.skipTest("Same device")
            dest = Path(tmp) / "docs"
            plan = self.actions.propose([{**self.move, "destination": str(dest)}])
            self.perform(plan)
            self.assertFalse(self.source.exists())
            self.assertEqual(dest.read_bytes(), b"original")
            self.perform(self.actions.undo(plan, 0))
            self.assertFalse(dest.exists())

    def test_shared_authentication_cannot_be_reused(self):
        action = {"op": "set_power", "profile": "performance"}
        with patch.object(shared, "preview", return_value={"current": "balanced"}), \
             patch.object(shared, "execute", side_effect=ValueError("Authentication denied")) as execute:
            plan = self.actions.propose([action])
            self.assertEqual(self.actions.review(plan)[0]["decision"], "admin")
            with self.assertRaises(ValueError):
                self.perform(plan)
            with self.assertRaises(ValueError):
                self.actions.step(plan)
            self.assertEqual(execute.call_count, 1)
            fresh = self.actions.retry(plan)
            with self.assertRaises(ValueError):
                self.perform(fresh)
            self.assertEqual(execute.call_count, 2)

    def test_stop_during_external_operation(self):
        plan = self.actions.propose([self.move])
        def before_move(action, expected, staging, check):
            other = Gateway(self.root / "state.db")
            try:
                other.stop()
                check()
            finally:
                other.close()
        with patch.object(file_actions, "move", before_move):
            with self.assertRaisesRegex(ValueError, "stop"):
                self.perform(plan)
        self.assertTrue(self.gateway.status()["stopped"])
        self.assertTrue(self.source.exists())
