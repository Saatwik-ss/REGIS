"""Real Flatpak transactions against a disposable, signed local repository."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


def fixture():
    from regis.actions import Actions
    from regis.gateway import Gateway

    home = Path.home()
    old = home / "data/applications/org.regis.Old.desktop"
    old.parent.mkdir(parents=True)
    entry = "[Desktop Entry]\nType=Application\nName=Editor\nExec=true %f\nMimeType=text/plain;\n"
    old.write_text(entry)
    from gi.repository import Gio
    Gio.DesktopAppInfo.new(old.name).set_as_default_for_type("text/plain")
    repo = home / "repo"
    arch = subprocess.check_output(["flatpak", "--default-arch"], text=True).strip()
    signer = "regis-test@example.invalid"
    subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-generate-key",
                    signer, "rsa2048", "sign", "1d"], check=True)
    key = home / "pub.gpg"
    key.write_bytes(subprocess.check_output(["gpg", "--export", signer]))

    def publish(kind, name, version):
        build = home / name
        (build / "files").mkdir(parents=True, exist_ok=True)
        (build / "export").mkdir(exist_ok=True)
        if kind == "Application":
            export = build / "export/share/applications/org.regis.TestApp.desktop"
            export.parent.mkdir(parents=True, exist_ok=True)
            export.write_text(entry)
        (build / "files" / "version").write_text(str(version))
        (build / "metadata").write_text(
            f"[{kind}]\nname=org.regis.{name}\nruntime=org.regis.TestRuntime/{arch}/stable\n")
        flags = ["--runtime", "--files=files"] if kind == "Runtime" else []
        subprocess.run(["flatpak", "build-export", *flags, "--gpg-sign=" + signer,
                        str(repo), str(build), "stable"], check=True)

    publish("Runtime", "TestRuntime", 1)
    publish("Application", "TestApp", 1)
    subprocess.run(["flatpak", "remote-add", "--user", "--gpg-import=" + str(key),
                    "regis", repo.as_uri()], check=True)
    gateway = Gateway(home / "state.db")
    actions = Actions(gateway)
    target = {"remote": "regis", "ref": f"app/org.regis.TestApp/{arch}/stable"}

    def perform(plan):
        actions.approve(plan, [0])
        actions.execute(plan)

    try:
        request = [dict(op="install_app", **target),
                   dict(op="set_default", desktop="org.regis.TestApp.desktop")]
        skipped = actions.propose(request)
        actions.approve(skipped, [1])
        assert all(r["state"] == "skipped" for r in actions.review(skipped))
        install = actions.propose(request)
        assert len(actions.review(install)[0]["preview"]["packages"]) == 2
        actions.approve(install, [0, 1])
        actions.step(install)
        gateway.stop()
        gateway.close()
        gateway = Gateway(home / "state.db")
        actions = Actions(gateway)
        gateway.resume()
        assert [r["state"] for r in actions.review(install)] == ["done", "interrupted"]
        fresh = actions.retry(install)
        perform(fresh)
        assert Gio.AppInfo.get_default_for_type("text/plain", False).get_id() == request[1]["desktop"]
        perform(actions.undo(fresh, 0))
        assert Gio.AppInfo.get_default_for_type("text/plain", False).get_id() == old.name
        publish("Application", "TestApp", 2)
        update = actions.propose([dict(op="update_app", **target)])
        publish("Application", "TestApp", 3)
        try:
            perform(update)
        except ValueError as exc:
            assert "changed" in str(exc), str(exc)
        else:
            raise AssertionError("Changed package deployed")
        update = actions.retry(update)
        perform(update)
        perform(actions.undo(update, 0))
        perform(actions.propose([dict(op="remove_app", **target)]))
    finally:
        gateway.close()


class FlatpakTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("flatpak") and shutil.which("gpg"), "Needs Flatpak and GPG")
    def test_per_user_install_update_changed_commit_rollback_and_remove(self):
        try:
            import gi
            gi.require_version("Flatpak", "1.0")
        except (ImportError, ValueError):
            self.skipTest("Needs Flatpak GI binding")
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "GNUPGHOME": home + "/keys",
                   "XDG_DATA_DIRS": home + "/flatpak/exports/share:/usr/share",
                   "FLATPAK_USER_DIR": home + "/flatpak", "XDG_DATA_HOME": home + "/data",
                   "XDG_CACHE_HOME": home + "/cache", "XDG_CONFIG_HOME": home + "/config"}
            Path(env["GNUPGHOME"]).mkdir(mode=0o700)
            try:
                result = subprocess.run([sys.executable, "-c",
                    "import runpy,sys; runpy.run_path(sys.argv[1])['fixture']()", __file__],
                    env=env, capture_output=True, text=True, timeout=90)
                self.assertEqual(result.returncode, 0, result.stderr)
            finally:
                if shutil.which("gpgconf"):
                    subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=env, check=False)
