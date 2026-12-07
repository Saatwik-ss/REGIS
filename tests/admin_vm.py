"""Exercise fresh graphical polkit challenges on an isolated signed VM.

Run from the repository as Linux uid 1000 with PYTHONPATH=. and pass
the image directory (system.img, disk.sig) and enrolled public key.
No personal home disk or password is accepted.
"""
from argparse import Namespace
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from updates import __main__ as vm


GUEST = '''
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import subprocess, time
from regis.actions import Actions
from regis.client import open_gateway
from regis import shared
from desktop.check_session import output, wait_for

password = Path("password").read_text()
Path("password").unlink()
for queue in ("Trial", "Other"):
    subprocess.run(["sudo", "-S", "/usr/sbin/lpadmin", "-p", queue, "-E",
                    "-v", "socket://127.0.0.1:9100", "-m", "raw"],
                    input=password+"\\n", text=True, check=True)
actions = Actions(open_gateway())
pause = dict(op="pause_queue", queue="Trial")
requests = [pause, pause, dict(op="resume_queue", queue="Trial"),
            dict(op="restart_printing")]
profile = shared.preview(dict(op="set_power", profile="balanced"))["current"]
requests += [dict(op="set_power", profile="power-saver" if profile=="balanced" else "balanced"),
             dict(op="set_power", profile=profile)]
if Path("/dev/virtio-ports/org.regis.ollama").exists():
    from regis import agent
    from regis.assistant import Assistant, Gtk
    guest = actions.gateway
    window = Assistant(guest)
    def composer():
        return window.body.get_children()[-1].get_children()
    prompt, send = composer()
    assert prompt.get_sensitive() and send.get_sensitive()
    prompt.set_text("My draft")
    guest.stop()
    window.render()
    prompt, send = composer()
    assert prompt.get_sensitive() and not send.get_sensitive()
    assert prompt.get_text() == "My draft"
    guest.resume()
    window.render()
    assert composer()[1].get_sensitive()
    window.hide()
    print("Chat input and emergency stop verified")
    op = dict(op="kernel_setting",key="vm.swappiness",value="35")
    try:
        actions.propose([op])
        raise AssertionError("Recovery enabled by default")
    except ValueError:
        pass
    agent.enable(guest,True)
    stale = actions.propose([op])
    agent.enable(guest,False)
    agent.enable(guest,True)
    assert actions.review(stale)[0]["decision"] == "deny"
    previous = shared.preview(op)["current"]
    sleeper = subprocess.Popen(["sleep","80"])
    requests += [op, dict(op,value=previous),dict(op="terminate_process",pid=str(sleeper.pid)),
                 dict(op="repair_terminal")]
def run(plan):
    return Actions(open_gateway()).execute(plan)
with ThreadPoolExecutor(1) as worker:
    for index, action in enumerate(requests):
        print(action)
        if action["op"] == "restart_printing":
            # A local sink holds an active job without printing anything.
            import socket
            sink = socket.socket()
            sink.bind(("127.0.0.1", 9100))
            sink.listen(4)
            for queue in ("Other", "Trial"):
                args = ["-H", "hold"] if queue == "Other" else []
                subprocess.run(["lp", "-d", queue, "-o", "raw", *args],
                               input="queue test" * (1000000 if queue == "Trial" else 1),
                               text=True, check=True)
            print(shared.preview(action))
            def printing():
                queues = shared.preview(action)["queues"]
                return any(j["state"] == 5 for j in queues["Trial"]["jobs"])
            wait_for("active print job", printing)
            queued = shared.preview(action)["queues"]
            assert queued["Other"]["jobs"]
        if action["op"] == "repair_terminal":
            subprocess.run(["sudo","-S","mv","/usr/bin/foot","/usr/bin/foot.test"],
                           input=password+"\\n",text=True,check=True)
        plan = actions.propose([action])
        actions.approve(plan, [0])
        future = worker.submit(run, plan)
        def prompt():
            if future.done():
                raise RuntimeError(str(future.result()))
            windows = output("wlrctl", "window", "list").stdout.lower()
            return "lxpolkit" in windows or "authentication" in windows
        wait_for("new administrator prompt", prompt)
        time.sleep(.4)
        from updates.guest import PORT
        with PORT.open("wb", buffering=0) as port:
            port.write(b'{"phase":"deny"}\\n' if index == 0 else b'{"phase":"authenticate"}\\n')
        try:
            result = future.result(timeout=12)
        except ValueError:
            if index != 0:
                raise
            assert not shared.preview(pause)["queues"]["Trial"]["paused"]
            print("denial preserved queue state")
            continue
        except TimeoutError:
            print(output("wlrctl", "window", "list").stdout)
            subprocess.run(["grim", "prompt.png"])
            subprocess.run(["wtype","-k","Escape","-s","150"])
            import os
            os._exit(1)
        assert index != 0 and result[0]["state"] == "done", result
        if action["op"] == "terminate_process":
            assert sleeper.wait(timeout=3)==-9
        if action["op"] == "repair_terminal":
            subprocess.run(["/usr/bin/foot","--version"],check=True)
        if index == 1:
            assert not shared.preview(dict(op="pause_queue", queue="Other"))["queues"]["Other"]["paused"]
        if action["op"] == "restart_printing":
            recovered = shared.preview(action)["queues"]
            for name in queued:
                assert [j["id"] for j in queued[name]["jobs"]] == [j["id"] for j in recovered[name]["jobs"]]
            assert "duplicate" in result[0]["result"]
        print(action["op"], "verified")
print("Shared controls passed")
'''


def trial(folder, image, key):
    disk = image / "system.img"
    subprocess.run(["openssl", "dgst", "-sha256", "-verify", key,
                    "-signature", image / "disk.sig", disk], check=True)
    home = folder / "home.img"
    account = folder / "seed/regis"
    account.mkdir(parents=True, mode=0o700)
    password = secrets.token_hex(9)
    (account / "password").write_text(password)
    (account / "qa.py").write_text(GUEST)
    (account / ".bashrc").write_text(
        'cd ~; timeout 85 python3 -u qa.py >report 2>&1; systemctl poweroff\n')
    with home.open("xb") as f:
        f.truncate(2**31)
    subprocess.run(["/usr/sbin/mkfs.ext4", "-q", "-F", "-E", "root_owner=0:0",
                    "-d", account.parent, home], check=True)
    args = Namespace(home=home, memory=4096, kvm=True, smoke_test=False, microphone=False, timeout=90)
    args.ollama = bool(os.environ.get("REGIS_BRIDGE"))
    cmd = ["qemu-system-x86_64", *vm.qemu_options(args, False)]
    if not args.ollama:
        cmd[cmd.index("-nic")+1] += ",restrict=on"
    monitor = str(folder / "monitor")
    cmd[cmd.index("-monitor")+1] = f"unix:{monitor},server=on,wait=off"

    def send(keys):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(monitor)
            for key in keys:
                sock.sendall(f"sendkey {key} 40\n".encode())
                time.sleep(.10)

    read = vm.read_report
    def report(stream):
        data = read(stream)
        if data and data.get("phase") == "login":
            for _ in range(3):
                time.sleep(1.5)
                send([*password, "ret"])
        if data and data.get("ready"):
            send(["ctrl-alt-t"])
        if data and data.get("phase") == "authenticate":
            send([*password, "ret"])
        if data and data.get("phase") == "deny":
            send(["esc"])
        return data

    def expire():
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(monitor)
            sock.sendall(b"quit\n")

    watchdog = threading.Timer(155, expire)
    watchdog.start()
    try:
        with patch.object(vm, "read_report", report):
            vm.run_vm(Namespace(ready=lambda _: None), args, None, disk, cmd, None)
    finally:
        watchdog.cancel()
        result = subprocess.check_output(["/usr/sbin/debugfs", "-R", "cat /regis/report", home], text=True)
        print(result.replace(password, "[redacted]"))
        if "Shared controls passed" not in result and os.environ.get("REGIS_TEST_CAPTURE"):
            with Path(os.environ["REGIS_TEST_CAPTURE"]).open("xb") as capture:
                subprocess.run(["/usr/sbin/debugfs", "-R", "cat /regis/prompt.png", home],
                               stdout=capture, check=True)
    if "Shared controls passed" not in result:
        raise SystemExit(1)


if __name__ == "__main__":
    if os.getuid() != 1000:
        raise SystemExit("Use the unprivileged guest-compatible UID 1000.")
    with tempfile.TemporaryDirectory() as temp:
        trial(Path(temp), Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
