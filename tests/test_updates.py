from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from updates.store import InvalidImage, Store, UpdateError


def openssl(*args):
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)


class BootTrials(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(keys.cleanup)
        cls.private = Path(keys.name) / "sign.pem"
        cls.public = Path(keys.name) / "verify.pem"
        openssl("genrsa", "-out", cls.private, "3072")
        openssl("pkey", "-in", cls.private, "-pubout", "-out", cls.public)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.home = self.directory / "home.img"
        self.home.write_bytes(bytes(4096))
        self.store = Store(self.directory / "slots")
        self.store.init(self.public)
        self.original = self.stage(b"original")
        token, _ = self.start()
        self.store.ready(token)

    def signed(self, content):
        source = self.directory / "update.img"
        signature = self.directory / "update.sig"
        source.write_bytes(content)
        openssl("dgst", "-sha256", "-sign", self.private, "-out", signature, source)
        return source, signature

    def stage(self, content):
        return self.store.stage(*self.signed(content))

    def start(self, **kwargs):
        return Store(self.store.path).start(self.home, **kwargs)

    def test_retry_and_automatic_rollback(self):
        update = self.stage(b"updated")
        first, disk = self.start()
        self.assertEqual(disk.stem, update)
        second, disk = self.start()
        self.assertEqual(disk.stem, update)
        with self.assertRaises(UpdateError):
            self.store.ready(first)
        self.home.write_bytes(b"new document, active stop and revoked approvals")
        third, disk = self.start()
        self.assertEqual(disk.stem, self.original)
        with self.assertRaises(UpdateError):
            self.store.ready(second)
        self.assertIn("twice", self.store.ready(third))
        self.assertEqual(self.home.read_bytes(), b"new document, active stop and revoked approvals")
        self.assertIsNone(self.store.status()["previous"])
        self.assertIsNone(self.store.status()["notice"])

    def test_successful_start_resets_attempts_and_manual_rollback_survives_restart(self):
        update = self.stage(b"updated")
        self.start()
        token, _ = self.start()
        self.store.ready(token)
        self.assertEqual(self.store.status()["attempts"], 0)
        self.assertEqual(self.start()[1].stem, update)
        self.assertEqual(self.start()[1].stem, update)
        self.assertEqual(self.start(previous=True)[1].stem, self.original)
        token, _ = self.start()
        self.assertIn("manual", self.store.ready(token))
        with self.assertRaises(UpdateError):
            self.store.ready(token)

    def test_cancelled_sign_in_is_neither_failure_nor_success(self):
        update = self.stage(b"updated")
        first, _ = self.start()
        second, _ = self.start()
        self.store.cancel(first)
        self.assertEqual(self.store.status()["attempts"], 2)
        self.store.cancel(second)
        self.store.cancel(second)
        self.assertEqual(self.store.status()["attempts"], 1)
        self.assertFalse(self.store.status()["confirmed"])
        with self.assertRaises(UpdateError):
            self.store.ready(second)
        self.assertEqual(self.start()[1].stem, update)

    def test_previous_is_always_a_successful_image(self):
        update = self.stage(b"updated")
        with self.assertRaises(UpdateError):
            self.stage(b"next")
        self.store.ready(self.start()[0])
        self.stage(b"next")
        self.assertEqual(self.start(previous=True)[1].stem, update)

    def test_bad_signature_and_interrupted_publish_leave_selection_unchanged(self):
        source, signature = self.signed(b"update")
        source.write_bytes(b"different")
        state = self.store.status()
        with self.assertRaises(InvalidImage):
            self.store.stage(source, signature)
        # Simulate failure after the disk is renamed but before the transaction commits.
        with patch("updates.store._sync_directory", side_effect=OSError):
            with self.assertRaises(OSError):
                self.stage(b"update")
        self.assertEqual(state, self.store.status())
        self.stage(b"update")

    def test_extra_signature_bytes_cannot_disguise_an_existing_image(self):
        source, signature = self.signed(b"original")
        with signature.open("ab") as file:
            file.write(b"trailing bytes")
        with self.assertRaises(InvalidImage):
            self.store.stage(source, signature)

    def test_corruption_after_staging_is_detected_on_every_start(self):
        update = self.stage(b"updated")
        self.store.ready(self.start()[0])
        self.store.disk(update).write_bytes(b"corrupt")
        token, disk = self.start()
        self.assertEqual(disk.stem, self.original)
        self.assertIn("signature", self.store.ready(token))

    def test_corrupted_fallback_is_never_started(self):
        self.stage(b"updated")
        self.store.disk(self.original).write_bytes(b"corrupt")
        with self.assertRaises(InvalidImage):
            self.start(previous=True)
        self.start()
        self.start()
        with self.assertRaises(InvalidImage):
            self.start()

    def test_enrollment_and_persistent_home_cannot_be_replaced_by_update(self):
        with self.assertRaises(FileExistsError):
            self.store.init(self.public)
        self.stage(b"update")
        alternate = self.directory / "other-home.img"
        alternate.touch()
        for home in (alternate, self.store.disk(self.original)):
            with self.assertRaises(UpdateError):
                self.store.start(home)
        self.assertEqual(self.store.status()["attempts"], 0)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("qemu-system-x86_64"),
                         "Linux QEMU boot harness required")
    def test_boot_without_guest_health_fails_even_when_emulator_exits_cleanly(self):
        # x86 BIOS boot sector: print '@' to ttyS0, power off using QEMU ACPI.
        code = bytes.fromhex("ba f8 03 b0 40 ee ba 04 06 b8 00 20 ef f4")
        disk = code.ljust(510, b"\0") + b"\x55\xaa" + bytes(1024 * 1024)
        self.stage(disk)
        result = subprocess.run(
            [sys.executable, "-m", "updates", "boot", str(self.store.path),
             str(self.home), "--smoke-test", "--memory", "256", "--timeout", "15"],
            capture_output=True, timeout=30,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"@", result.stdout, result.stderr)
        self.assertIn(b"Guest did not finish", result.stderr)
        self.assertEqual(self.store.status()["attempts"], 1)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("qemu-system-x86_64"),
                         "Linux QEMU boot harness required")
    def test_unattended_restart_retries_then_boots_verified_fallback(self):
        from argparse import Namespace
        from updates.__main__ import boot, run_session

        # Both images execute real firmware. Stub only the fallback's health check.
        reset = bytes.fromhex("b0 fe e6 64 f4")
        poweroff = bytes.fromhex("ba 04 06 b8 00 20 ef f4")

        def bootable(code):
            return code.ljust(510, b"\0") + b"\x55\xaa" + bytes(1024 * 1024)

        fallback = self.stage(bootable(poweroff))
        self.store.ready(self.start()[0])
        update = self.stage(bootable(reset))
        starts = []

        def observe(store, args, token, host, proc, shutdown):
            selected = store.status()["active"]
            starts.append(selected)
            if selected == fallback:
                self.assertEqual(proc.wait(timeout=15), 0)
                self.assertEqual(shutdown.result(timeout=10), "guest-shutdown")
                self.assertIn("twice", store.ready(token))
                return False
            self.assertEqual(shutdown.result(timeout=15), "guest-reset")
            return run_session(store, args, token, host, proc, shutdown)

        args = Namespace(home=self.home, previous=False, menu=False, kvm=False,
                         timeout=15, headless=True, memory=256, smoke_test=False, microphone=False)
        with patch("updates.__main__.run_session", observe):
            boot(self.store, args)
        self.assertEqual(starts, [update, update, fallback])


if __name__ == "__main__":
    unittest.main()
