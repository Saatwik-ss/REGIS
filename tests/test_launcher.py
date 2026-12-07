import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "linux", "WSL launcher needs Linux flock")
class LauncherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "desktop-home.img").touch()
        for variant in ("desktop-images", "desktop-basic"):
            (self.home / variant).mkdir()
            (self.home / variant / "boot.sqlite").touch()
        fake = self.home / "python3"
        fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        fake.chmod(0o700)

    def launch(self, *flags, reply=""):
        return subprocess.run(["sh", "image/launch", *flags], text=True, input=reply,
                              capture_output=True, timeout=5, env={
                                  **os.environ, "HOME": str(self.home),
                                  "PATH": str(self.home) + ":" + os.environ["PATH"]})

    def test_remember_choice_and_switch_without_changing_home(self):
        for args, reply, variant in [((), "2\n", "desktop-basic"),
                                     ((), "", "desktop-basic"),
                                     (("--choose-model",), "1\n", "desktop-images")]:
            result = self.launch(*args, "--microphone", reply=reply)
            self.assertEqual(result.returncode, 0, result.stderr)
            flags = ["--ollama"] if variant == "desktop-images" else []
            self.assertEqual(result.stdout.splitlines()[-4-len(flags):], [
                str(self.home / variant), str(self.home / "desktop-home.img"),
                "--kvm", *flags, "--microphone"])

    def test_refuse_smoke_and_concurrent_boot(self):
        import fcntl
        self.assertNotEqual(self.launch("--smoke-test", reply="1\n").returncode, 0)
        with (self.home / "desktop-home.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertNotEqual(self.launch(reply="2\n").returncode, 0)
        self.assertFalse((self.home / ".regis-model-choice").exists())

    def test_backup_is_private_and_verified(self):
        from updates.backup import snapshot, export
        disk = self.home / "desktop-home.img"
        with disk.open("wb") as out:
            out.seek(1048576)
            out.write(b"home")
        folder = snapshot(disk, self.home / "backups")
        self.assertEqual((folder / "home.img").read_bytes(), disk.read_bytes())
        self.assertEqual(folder.stat().st_mode & 0o077, 0)
        subprocess.run(["sha256sum", "--check", "SHA256SUMS"], cwd=folder, check=True)
        dest = self.home / "export"
        archive = export(folder, dest)
        subprocess.run(["tar", "-xf", archive], cwd=dest, check=True)
        subprocess.run(["sha256sum", "--check", "SHA256SUMS"], cwd=dest, check=True)
        self.assertEqual((dest / "home.img").read_bytes(), disk.read_bytes())
