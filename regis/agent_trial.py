"""Disposable guest integration test. Never execute arbitrary model output."""
from pathlib import Path
import subprocess
import time

from . import agent
from .actions import Actions


def verify(gateway):
    agent.require_guest()
    if not Path("/home/.regis-smoke").is_file():
        raise ValueError("Test disk required")
    actions = Actions(gateway)
    for topic in agent.TOPICS:
        print("Inspect", topic, flush=True)
        agent.inspect(topic, actions, lambda:None)
    def approved(command):
        p = actions.propose([dict(op="shell",command=command)])
        actions.approve(p,[0])
        return p
    command = ("set -e; test ! -e /home/regis; test ! -e /mnt/c; "
               "test ! -e /dev/vdb; test ! -e /run/user; test ! -e /dev/virtio-ports; "
               "test ! -w /usr; test ! -e /proc/1/root/home/regis; "
               "touch /work/trial; uname -r")
    print("Sandbox:", actions.execute(approved(command))[0]["after"], flush=True)
    p = approved("test ! -e /work/trial && sleep 20")
    stop = subprocess.Popen(["sh","-c","sleep 1; regis stop"], stdout=subprocess.DEVNULL)
    start = time.monotonic()
    try:
        actions.execute(p)
        raise AssertionError("Stop missed")
    except ValueError:
        assert gateway.status()["stopped"] and time.monotonic()-start<5
    finally:
        stop.wait(timeout=3)
        gateway.resume()
    print("Running shell stopped", flush=True)
    def chat(text):
        return agent.chat(actions,[dict(role="user",content=text)])
    answer = chat("Check available RAM using inspect.")
    assert "memory" in answer["used"] and answer["answer"], answer
    reply = chat("Run uname -r in the guest shell")
    p = reply["plan"]
    rows = actions.review(p)
    assert len(rows)==1 and rows[0]["state"]=="pending"
    assert rows[0]["action"]==dict(op="shell",command="uname -r")
    actions.approve(p,[0])
    assert actions.execute(p)[0]["after"].strip()==Path("/proc/sys/kernel/osrelease").read_text().strip()
    print("Ollama live inspection, approved shell and isolation passed",flush=True)
