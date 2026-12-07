from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from regis import work
from regis.gateway import Gateway


@unittest.skipUnless(sys.platform == "linux", "Linux boot identity required")
class RecoveryTests(unittest.TestCase):
    unit = "regis-job-build.scope"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.gateway = Gateway(root / "state.db")
        self.addCleanup(self.gateway.close)
        self.control = root / "cpu.weight"
        self.control.write_text("100")
        self.enterContext(patch.object(work, "group", return_value=root))
        self.active = self.enterContext(patch.object(work, "active", return_value=dict(id="first", test=False)))
        self.enterContext(patch.object(work.subprocess, "run")).return_value.returncode = 0
        work.save_rule(self.gateway, self.unit, "lower_priority")

    def tick(self):
        with patch.object(work.time, "sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                work.monitor(self.gateway)
        return self.control.read_text().strip()

    def test_test_calls_excluded_and_lost_signal_restores(self):
        self.active.return_value["test"] = True
        self.assertEqual(self.tick(), "100")
        self.active.return_value["test"] = False
        self.assertEqual(self.tick(), "20")
        self.assertEqual(self.tick(), "20")
        self.active.return_value = None
        self.assertEqual(self.tick(), "100")

    def test_manual_override_is_preserved_for_same_call(self):
        self.assertEqual(self.tick(), "20")
        self.control.write_text("55")
        work.restore(self.gateway, self.unit)
        self.assertEqual(self.tick(), "55")

    def test_resume_keeps_unselected_rules_paused(self):
        self.assertEqual(self.tick(), "20")
        self.gateway.stop()
        self.gateway.resume()
        self.assertEqual(self.tick(), "100")
        self.active.return_value["id"] = "second"
        self.assertEqual(self.tick(), "100")
        work.save_rule(self.gateway, self.unit, "lower_priority")
        self.assertEqual(self.tick(), "20")

    def test_revocation_restores_even_if_immediately_reenabled(self):
        self.assertEqual(self.tick(), "20")
        self.gateway.set_permission("lower_priority", False)
        self.gateway.set_permission("lower_priority", True)
        self.assertEqual(self.tick(), "100")
