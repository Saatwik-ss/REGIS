"""Windows parent. Only the fixed HTTP client receives model input."""
import http.client
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from .ollama import MODEL, respond, MAX


def _ollama_has_model():
    connection = http.client.HTTPConnection("127.0.0.1", 11434, timeout=3)
    try:
        connection.request("GET", "/api/tags")
        response = connection.getresponse()
        if response.status != 200:
            return None
        models = json.loads(response.read(MAX)).get("models", [])
        return any(m.get("name") == MODEL or m.get("model") == MODEL for m in models)
    except (OSError, ValueError):
        return None
    finally:
        connection.close()


def ensure_ollama_model(pull=False):
    """Ensure local Ollama is running and has MODEL when requested or confirmed."""
    status = _ollama_has_model()
    if status is True:
        return
    if not shutil.which("ollama"):
        if pull:
            raise SystemExit(f"Ollama CLI not found. Install Ollama first to download {MODEL}.")
        return
    if status is None:
        if not pull:
            if not sys.stdin.isatty():
                return
            reply = input("Local Ollama service is offline. Start Ollama now? [Y/n] ").strip().lower()
            if reply not in ("", "y", "yes"):
                return
        subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(20):
            time.sleep(0.5)
            status = _ollama_has_model()
            if status is not None:
                break
        if status is True:
            return
    if status is False:
        if not pull:
            if not sys.stdin.isatty():
                return
            reply = input(f"Model {MODEL} is not installed in local Ollama. Download {MODEL} now? [Y/n] ").strip().lower()
            if reply not in ("", "y", "yes"):
                return
        subprocess.run(["ollama", "pull", MODEL], check=True)


def stop_vm(stop_ollama=False):
    """Gracefully shut down any running REGIS VM in REGIS-Dev, then run wsl --shutdown."""
    running = subprocess.run(["wsl.exe", "--list", "--running", "--quiet"],
                             capture_output=True).stdout.decode("utf-16-le", errors="ignore")
    if "REGIS-Dev" in running:
        subprocess.run(
            ["wsl.exe", "-d", "REGIS-Dev", "-u", "regis", "--exec", "sh", "-c",
             "pkill -INT -f 'updates boot' >/dev/null 2>&1 || true; "
             "i=0; while pgrep -x qemu-system-x86_64 >/dev/null 2>&1 && [ $i -lt 40 ]; do "
             "sleep 0.5; i=$((i+1)); done; "
             "pkill -TERM -x qemu-system-x86_64 >/dev/null 2>&1 || true"],
            check=False,
        )
    subprocess.run(["wsl.exe", "--shutdown"], check=True)
    if stop_ollama:
        for proc_name in ("ollama app.exe", "ollama.exe"):
            subprocess.run(["taskkill", "/F", "/IM", proc_name],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    print("REGIS stopped and WSL shut down.")
    return 0


def main(args):
    if "--stop" in args:
        return stop_vm(stop_ollama="--stop-ollama" in args or "--all" in args)
    pull = any(flag in args for flag in ("--pull-ollama", "--pull-models"))
    args = [a for a in args if a not in ("--pull-ollama", "--pull-models")]
    wsl = ["wsl.exe", "-d", "REGIS-Dev", "-u", "regis", "--exec"]
    cmd = ["sh", "image/launch", *args]
    if args[:1] == ["--trial"]:
        cmd = ["python3", "-m", "updates", "boot", *args[1:], "--smoke-test", "--kvm", "--ollama"]
    elif args[:1] == ["--admin-trial"]:
        cmd = ["env", "PYTHONPATH=.", "python3", "tests/admin_vm.py", *args[1:]]
    if "--no-ollama" in args:
        return subprocess.call(wsl + cmd)
    if args[:1] not in (["--trial"], ["--admin-trial"]):
        ensure_ollama_model(pull=pull)
    peer = subprocess.Popen(wsl + ["python3", "-m", "updates.ollama"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    def pump():
        try:
            while line := peer.stdout.readline(MAX+1):
                peer.stdin.write(respond(line) + b"\n")
                peer.stdin.flush()
        except (OSError, ValueError):
            pass
    try:
        path = peer.stdout.readline(128).decode("ascii").strip()
        if not re.fullmatch(r"/tmp/tmp[a-z0-9_]+/channel", path):
            raise SystemExit("Private REGIS inference channel unavailable.")
        threading.Thread(target=pump, daemon=True).start()
        return subprocess.call(wsl + ["env", "REGIS_BRIDGE="+path, *cmd])
    finally:
        peer.stdin.close()
        try:
            peer.wait(timeout=5)
        except subprocess.TimeoutExpired:
            peer.terminate()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
