"""Regressions in the host display setup and guest test process lifetime."""

import os
from argparse import Namespace
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, call, patch

from updates.__main__ import StartupFailure, audio_options, check_startup, display_environment, run_session
from updates.guest import smoke
from updates.store import UpdateError


class BootProtocolTests(unittest.TestCase):
    def test_password_entry_suspends_startup_timeout_until_session_starts(self):
        host = Mock()
        reports = BytesIO(b'{"phase":"login"}\n{"phase":"session"}\n{"ready":true}\n')
        args = Namespace(smoke_test=False, timeout=60)
        self.assertEqual(check_startup(host, reports, args), ({"ready": True}, False))
        self.assertEqual(host.settimeout.call_args_list, [call(60), call(None), call(60)])

    def test_return_to_password_prompt_after_shell_crash_counts_as_failure(self):
        reports = BytesIO(b'{"phase":"session"}\n{"phase":"login"}\n')
        with self.assertRaises(StartupFailure):
            check_startup(Mock(), reports, Namespace(smoke_test=False, timeout=60))

    def test_healthy_guest_reset_restarts_and_guest_poweroff_exits(self):
        for reason in ("guest-reset", "guest-shutdown"):
            with self.subTest(reason=reason):
                store = Mock()
                store.ready.return_value = None
                host = Mock()
                host.makefile.return_value = BytesIO(b'{"ready":true}\n')
                proc = Mock()
                proc.wait.return_value = 0
                shutdown = Mock()
                shutdown.result.return_value = reason
                args = Namespace(smoke_test=False, timeout=60)
                restart = run_session(store, args, "nonce", host, proc, shutdown)
                self.assertEqual(restart, reason == "guest-reset")
                store.ready.assert_called_once_with("nonce")

    def test_microphone_is_opt_in_and_unavailable_during_smoke(self):
        playback = audio_options(True, False, False)
        self.assertIn("pa,id=sound,in.voices=0", playback)
        self.assertIn("hda-output,audiodev=sound", playback)
        wslg = audio_options(True, False, False, server="unix:/mnt/wslg/PulseServer")
        self.assertIn("pa,id=sound,server=unix:/mnt/wslg/PulseServer,in.voices=0", wslg)
        self.assertIn("hda-duplex,audiodev=sound", audio_options(True, False, True))
        self.assertIn("none,id=sound,in.voices=0", audio_options(True, True, False))
        with self.assertRaises(UpdateError):
            audio_options(True, True, True)


@unittest.skipUnless(sys.platform == "linux", "Linux display and process groups")
class SessionTests(unittest.TestCase):
    def test_wslg_socket_outside_systemd_runtime_directory(self):
        socket = Path("/mnt/wslg/runtime-dir/wayland-0")
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/run/user/1000"}, clear=True):
            with patch.object(Path, "is_socket", lambda path: path == socket):
                env = display_environment()
            self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1000")
            self.assertEqual(env["WAYLAND_DISPLAY"], str(socket))
            self.assertEqual(env["GDK_BACKEND"], "wayland")
            self.assertNotIn("GDK_BACKEND", os.environ)

    def test_failed_smoke_reports_error_even_if_child_inherits_output(self):
        popen = subprocess.Popen
        script = """
import subprocess, sys
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
sys.exit("editor failed")
"""

        def run_fixture(args, **kwargs):
            return popen([sys.executable, "-c", script], **kwargs)

        start = time.monotonic()
        with patch("updates.guest.subprocess.Popen", run_fixture):
            result = smoke()
        self.assertFalse(result["passed"])
        self.assertIn("editor failed", result["output"])
        self.assertLess(time.monotonic() - start, 10)
