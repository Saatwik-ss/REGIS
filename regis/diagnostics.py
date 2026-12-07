"""Offline explanation trial. The model receives numeric observations only."""

import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time


BUNDLE = Path("/opt/regis-model")
SAMPLE = "Disk capacity: 100 GiB. Used: 95 GiB. Available: 5 GiB. Used percentage: 95%."


def request(address, method, path, body=None):
    connection = http.client.HTTPConnection("localhost")
    try:
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(90)
        connection.sock.connect(str(address))
        connection.request(method, path, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f"Local inference returned HTTP {response.status}")
        return json.loads(response.read())
    finally:
        connection.close()


@contextmanager
def loaded(server, model, threads, on_start=None):
    if not model.is_file() or not server.is_file():
        raise FileNotFoundError("Install the optional model and CPU runtime to run diagnostics.")
    with tempfile.TemporaryDirectory() as private, tempfile.TemporaryFile() as log:
        address = Path(private) / "model.sock"
        command = [str(server.resolve()), "--offline", "--no-webui", "--host", str(address),
                   "--model", str(model.resolve()), "--parallel", "1", "--threads", str(threads),
                   "--ctx-size", "2048", "--reasoning", "off", "-ngl", "0"]
        process = subprocess.Popen(command, cwd=private, stdout=log, stderr=subprocess.STDOUT,
                                   env={"PATH": os.defpath, "HOME": private, "LANG": "C.UTF-8"})
        try:
            if on_start:
                on_start(process)
            deadline = time.monotonic() + 90
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    if request(address, "GET", "/health").get("status") == "ok":
                        break
                except OSError:
                    pass
                time.sleep(0.05)
            else:
                log.seek(max(0, os.fstat(log.fileno()).st_size - 1500))
                raise RuntimeError("Local model could not start. " + log.read().decode(errors="replace"))
            yield address, process.pid
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def explain(address, evidence):
    prompt = ("Summarize disk usage in one sentence. Use the exact percentage used and "
              "amount available. Example: 72% of disk space is used and 28 GiB remains "
              "available. Now summarize these measurements: " + evidence)
    data = {"messages": [{"role": "user", "content": prompt}],
            "temperature": 0, "max_tokens": 96, "cache_prompt": False}
    answer = request(address, "POST", "/v1/chat/completions", json.dumps(data))["choices"][0]
    text = answer["message"]["content"]
    if answer["finish_reason"] != "stop" or not text:
        raise ValueError("Model did not return a complete explanation.")
    return text


def consistent(evidence, answer):
    """Catch mismatched quantities and false 'full' claims in the disk trial."""
    percentage = re.search(r"Used percentage: (\d+%)", evidence)[1]
    available = re.search(r"Available: (\d+ [GM]iB)", evidence)[1]
    quantities = r"\b\d+(?:\.\d+)?(?:%| [GM]iB)?"
    reported = set(re.findall(quantities, answer))
    if not {percentage, available} <= reported <= set(re.findall(quantities, evidence)):
        return False
    if not available.startswith("0 ") and re.search(r"\b(?:is|completely) full\b", answer, re.I):
        return False
    return True


def measure(server, model, evidence, runs, threads):
    start = time.monotonic()
    with loaded(server, model, threads) as (address, pid):
        for run in range(runs):
            if run:
                start = time.monotonic()
            text = explain(address, evidence)
            seconds = time.monotonic() - start
            memory = next(line for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                          if line.startswith("VmHWM:"))
            yield dict(model=model.name, model_bytes=model.stat().st_size, threads=threads,
                       already_loaded=bool(run), seconds=round(seconds, 3),
                       peak_rss_kib=int(memory.split()[1]), evidence=evidence,
                       quantities_match=consistent(evidence, text), explanation=text)


def home_usage():
    total, used, free = shutil.disk_usage(Path.home())
    return (f"Disk capacity: {total / 2**20:.0f} MiB. Used: {used / 2**20:.0f} MiB. "
            f"Available: {free / 2**20:.0f} MiB. Used percentage: {100 * used / total:.0f}%.")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--server", type=Path, default=BUNDLE / "runtime/llama-server")
    cli.add_argument("--model", type=Path, default=BUNDLE / "qwen3-0.6b.gguf")
    cli.add_argument("--threads", type=int, default=2)
    cli.add_argument("--runs", type=int, default=1)
    cli.add_argument("--home", action="store_true", help="Explain home disk totals instead of sample data")
    args = cli.parse_args()
    if args.runs < 1 or args.threads < 1:
        cli.error("Runs and threads must be positive.")
    try:
        evidence = home_usage() if args.home else SAMPLE
        for result in measure(args.server, args.model, evidence, args.runs, args.threads):
            print(json.dumps(result), flush=True)
    except (OSError, ValueError, RuntimeError) as exc:
        cli.exit(1, f"Diagnostic unavailable: {exc}\n")


if __name__ == "__main__":
    main()
