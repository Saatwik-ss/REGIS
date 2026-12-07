"""Guest-only tool dispatcher. No model output can approve or execute a plan."""
import json
import os
from pathlib import Path
import select
import subprocess
import time
import uuid

from updates.ollama import MAX, OPS, TOPICS

PORT = Path("/dev/virtio-ports/org.regis.ollama")
GRANT = Path("/run/user/1000/regis-recovery")


def grant(state):
    if state["stopped"] or not state["permissions"]["inspect"] or not PORT.exists() or not GRANT.exists():
        return None
    token = GRANT.read_text()
    prefix = f"{state['epoch']}.{state['grants']['inspect']}."
    return token if token.startswith(prefix) else None


def enable(gateway, enabled):
    require_guest()
    with gateway._transaction() as state:
        GRANT.unlink(missing_ok=True)
        if enabled:
            if state["stopped"] or not state["permissions"]["inspect"]:
                raise ValueError("Enable guest tools first.")
            with GRANT.open("x") as file:
                file.write(f"{state['epoch']}.{state['grants']['inspect']}.{uuid.uuid4().hex}")
        gateway._log("guest-admin", "Enabled" if enabled else "Disabled")


def require_guest():
    if not (PORT.is_char_device() and os.getuid() == 1000
            and Path("/etc/regis-test-root").is_file()
            and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
            and Path("/home").is_mount()
            and os.stat("/home").st_dev == os.stat("/dev/vdb").st_rdev):
        raise ValueError("Guest tools require the isolated REGIS QEMU session.")


def exchange(messages, check):
    require_guest()
    ident = uuid.uuid4().hex
    packet = b"\n" + json.dumps(dict(id=ident,messages=messages)).encode() + b"\n"
    if len(packet) > MAX:
        raise ValueError("Conversation too large. Start a new chat.")
    fd = os.open(PORT, os.O_RDWR | os.O_NONBLOCK)
    buffer = b""
    deadline = time.monotonic()+75
    try:
        while time.monotonic() < deadline:
            check()
            ready, writable, _ = select.select([fd], [fd] if packet else [], [], .1)
            if writable:
                packet = packet[os.write(fd, packet[:4096]):]
            if ready:
                chunk = os.read(fd,4096)
                if not chunk:
                    raise ConnectionError("Inference bridge disconnected")
                buffer += chunk
                if len(buffer) > MAX+4096:
                    raise ValueError("Response too large")
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n",1)
                    if not line:
                        continue
                    try:
                        reply = json.loads(line)
                    except ValueError:
                        continue  # An interrupted previous response can leave a partial frame.
                    if reply.get("id") == ident:
                        if "error" in reply:
                            raise ValueError(reply["error"])
                        return reply["message"]
        raise TimeoutError("Ollama timed out. Retry or select Offline.")
    finally:
        os.close(fd)


COMMANDS = {
    "processes": ["ps","-eo","pid,comm,pcpu,rss","--sort=-pcpu"],
    "services": ["systemctl","list-units","--type=service","--no-pager","--plain"],
    "cpu": ["lscpu"], "memory":["free","-h"], "disk":["df","-h","/","/home"],
    "network":["nmcli","device","status"], "power":["upower","-d"],
    "journal":["journalctl","--no-pager","-b","-n","20","-o","short"],
    "apps":["flatpak","list","--app"], "packages":["dpkg-query","-W","-f=${Package} ${Version}\\n"]}


def capture(cmd, check, seconds=6, limit=4096, truncate=True):
    require_guest()
    check()
    proc = subprocess.Popen(cmd, cwd="/", stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    end = time.monotonic()+seconds
    output = bytearray()
    try:
        while time.monotonic() < end:
            check()
            if select.select([proc.stdout], [], [], .1)[0]:
                block = os.read(proc.stdout.fileno(),4096)
                if not block:
                    if proc.poll() is None:
                        time.sleep(.02)
                        continue
                    value = output.decode(errors="replace").replace("\x00","")
                    if proc.returncode:
                        raise ValueError(f"Exit {proc.returncode}. {value[:500]}")
                    return value
                output.extend(block)
                if len(output)>limit:
                    if truncate:
                        return output[:limit].decode(errors="replace")+" [truncated]"
                    raise ValueError("Shell output limit exceeded.")
        raise ValueError("Guest tool timed out.")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=3)
        proc.stdout.close()


def shell(command, check):
    require_guest()
    unit = "regis-command-"+uuid.uuid4().hex+".scope"
    cmd = ["/usr/bin/systemd-run","--user","--scope","--quiet","--unit="+unit,
           "--expand-environment=no","-p","TasksMax=48","-p","MemoryMax=256M",
           "-p","CPUQuota=100%","-p","RuntimeMaxSec=35s","--",
           "/usr/bin/bwrap","--unshare-all","--unshare-user","--disable-userns","--new-session",
           "--die-with-parent","--cap-drop","ALL","--clearenv","--setenv","PATH","/usr/bin:/bin",
           "--setenv","HOME","/work","--ro-bind","/usr","/usr",
           "--symlink","usr/bin","/bin","--symlink","usr/lib","/lib",
           "--symlink","usr/lib64","/lib64","--proc","/proc","--dev","/dev",
           "--tmpfs","/tmp","--tmpfs","/work","--chdir","/work","/bin/sh","-c",command]
    try:
        return capture(cmd,check,30,8192,False)
    finally:
        subprocess.run(["systemctl","--user","kill","--signal=KILL",unit],
                       capture_output=True,timeout=3)


def inspect(topic, actions, check):
    from . import shared, work
    require_guest()
    check()
    gateway = actions.gateway
    if topic not in TOPICS:
        raise ValueError("Unknown inspection")
    with gateway._transaction():
        check()
        gateway._log("guest-inspect",topic)
    if topic in COMMANDS:
        (exe,*args) = COMMANDS[topic]
        value = capture(["/usr/bin/"+exe,*args],check)
        if topic == "cpu":
            value = f"Load averages {os.getloadavg()}\n"+value
        if topic == "power":
            value = capture(["/usr/bin/powerprofilesctl","get"],check)+value
        if topic == "apps":
            from gi.repository import Gio
            value += "\n" + ", ".join(a.get_id() for a in Gio.AppInfo.get_all() if a.get_id())
        return value
    if topic == "jobs":
        return {job:{key:(work.group(job)/key).read_text().strip()
                     for key in ("cpu.weight","cgroup.freeze")} for job in work.jobs()[:50]}
    if topic == "queues":
        return shared.preview({"op":"restart_printing"})
    if topic == "gateway":
        state = gateway.status()
        return dict(stopped=state["stopped"], permissions=state["permissions"],rules=work.rules(gateway),
                    recovery=bool(grant(gateway._state())))
    if topic == "kernel":
        return {"version":os.uname().release, **{key: (Path("/proc/sys")/key.replace(".","/")).read_text().strip()
                                                for key in shared.TUNABLES}}
    if topic == "reviews":
        return {p:[(r["effect"],r["state"],r["result"],str(r.get("after",""))[:800]) for r in actions.review(p)]
                for p in actions.plans(5)}
    if topic == "audit":
        return gateway.audit(12)
    return dict(actions=OPS, guide=Path(__file__).with_name("help.txt").read_text())


def chat(actions, messages, cancelled=lambda:False):
    require_guest()
    gateway = actions.gateway
    initial = gateway._state()
    def check():
        state = gateway._state()
        if (cancelled() or state["stopped"] or state["epoch"] != initial["epoch"]
                or state["grants"]["inspect"] != initial["grants"]["inspect"]):
            raise ValueError("Request cancelled or permission changed.")
    history = list(messages[-3:])
    used = []
    for _ in range(5):
        check()
        reply = exchange(history,check)
        check()
        calls = []
        for c in reply["tool_calls"]:
            if c not in calls:
                calls.append(c)
        reply["tool_calls"] = calls
        if not calls:
            return dict(answer=reply["content"],task=None,used=used)
        if not initial["permissions"]["inspect"] or len(calls)+len(used)>8:
            raise ValueError("Guest tools disabled or request limit reached.")
        history.append(dict(role="assistant",**reply))
        proposals = []
        for call in calls:
            fn = call["function"]
            args = fn["arguments"]
            if fn["name"] in OPS:
                if not isinstance(args,dict) or set(args)!=set(OPS[fn["name"]].split()):
                    raise ValueError("Invalid action fields")
                proposals.append(dict(op=fn["name"],**args))
                continue
            if fn["name"] != "inspect" or set(args)!={"topic"} or args["topic"] not in TOPICS:
                raise ValueError("Unsupported tool call")
            topic = args["topic"]
            used.append(topic)
            try:
                data = json.dumps(inspect(topic,actions,check),ensure_ascii=False)
            except (ValueError,OSError,RuntimeError) as exc:
                data = "Unavailable: "+str(exc)
            check()
            if len(data)>2500:
                data = data[:2500]+" [partial]"
            history.append(dict(role="tool",tool_name="inspect",content=data))
        if proposals:
            if len(proposals)>8:
                raise ValueError("Too many changes")
            plan = actions.propose(proposals, agent_check=check)
            return dict(answer=f"Review {plan} is ready. Nothing has run.",task=None,plan=plan,used=used)
    raise ValueError("Tool round limit reached. Narrow your question.")
