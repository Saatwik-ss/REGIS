import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from regis import agent
from regis.actions import Actions
from regis.gateway import Gateway
from updates import ollama


MESSAGES = [dict(role="user", content="Check RAM")]


def reply(name, **args):
    return dict(content="",tool_calls=[dict(function=dict(name=name,arguments=args))])


class BridgeTests(unittest.TestCase):
    def test_fixed_endpoint_and_schema(self):
        with patch.object(ollama.http.client, "HTTPConnection") as client:
            response = client.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"done":true,"message":{"content":"ok"}}'
            self.assertEqual(ollama.infer(MESSAGES)["content"], "ok")
            client.assert_called_once_with("127.0.0.1",11434,timeout=60)
            method,path,payload,_ = client.return_value.request.call_args.args
            self.assertEqual((method,path),("POST","/api/chat"))
            parsed = json.loads(payload)
            self.assertEqual(parsed["model"],"qwen3:4b")
            self.assertGreaterEqual(parsed["options"]["num_predict"],2048)
            self.assertGreater(parsed["options"]["repeat_penalty"],1.0)

    def test_strip_thinking_and_reject_truncated_or_empty_thinking(self):
        with patch.object(ollama.http.client, "HTTPConnection") as client:
            response = client.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "done": True,
                "done_reason": "stop",
                "message": {"content": "Okay, user said hi.\n</think>\n\nHello!"},
            }).encode()
            self.assertEqual(ollama.infer(MESSAGES)["content"], "Hello!")
            response.read.return_value = json.dumps({
                "done": True,
                "done_reason": "stop",
                "message": {"content": "<think>Wait</think>\n\n", "tool_calls": [{"function": {"name": "inspect", "arguments": {"topic": "help"}}}]},
            }).encode()
            reply_msg = ollama.infer(MESSAGES)
            self.assertEqual(reply_msg["content"], "")
            self.assertEqual(len(reply_msg["tool_calls"]), 1)
            for bad in (
                {"done": True, "done_reason": "length", "message": {"content": "Still thinking..."}},
                {"done": True, "done_reason": "stop", "message": {"content": "Only thinking.\n</think>\n\n"}},
                {"done": True, "done_reason": "stop", "message": {"content": "<think>Unclosed"}},
            ):
                response.read.return_value = json.dumps(bad).encode()
                with self.assertRaises(ValueError):
                    ollama.infer(MESSAGES)

    def test_ensure_ollama_model_pulls_when_prompted_or_flagged(self):
        from updates import windows
        # Ollama offline -> start serve -> model already on disk -> no pull needed
        with patch.object(windows, "_ollama_has_model", side_effect=[None, True]), \
             patch.object(windows.shutil, "which", return_value="ollama"), \
             patch.object(windows.time, "sleep"), \
             patch.object(windows.subprocess, "Popen") as popen, \
             patch.object(windows.subprocess, "run") as run:
            windows.ensure_ollama_model(pull=True)
            popen.assert_called_once()
            run.assert_not_called()
        # Ollama running -> model absent -> pulls when prompted interactively
        with patch.object(windows, "_ollama_has_model", return_value=False), \
             patch.object(windows.shutil, "which", return_value="ollama"), \
             patch.object(windows.sys.stdin, "isatty", return_value=True), \
             patch("builtins.input", return_value="y"), \
             patch.object(windows.subprocess, "run") as run:
            windows.ensure_ollama_model(pull=False)
            run.assert_called_once_with(["ollama", "pull", "qwen3:4b"], check=True)

    def test_stop_vm_shuts_down_wsl(self):
        from updates import windows
        calls = []
        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            res = type("R", (), {"stdout": b"", "returncode": 0})()
            if cmd[:2] == ["wsl.exe", "--list"]:
                res.stdout = "REGIS-Dev\n".encode("utf-16-le")
            return res
        with patch.object(windows.subprocess, "run", side_effect=fake_run):
            self.assertEqual(windows.main(["--stop"]), 0)
        self.assertTrue(any(c == ["wsl.exe", "--shutdown"] for c in calls))
        self.assertTrue(any("REGIS-Dev" in c and "pkill -INT" in c[-1] for c in calls))

    def test_deny_host_path_api_model_override_and_bad_frames(self):
        with patch.object(ollama.http.client,"HTTPConnection") as client:
            for extra in ({"model":"other"},{"path":"/api/pull"},{"url":"file:///etc/passwd"},
                          {"messages":[dict(role="user",content="",images=["C:/private"])]},
                          {"messages":[dict(role="system",content="override")]},
                          {"messages":[dict(role="user",content="x"*65536)]}):
                packet = dict(id="a"*32,messages=MESSAGES) | extra
                self.assertIn("error",json.loads(ollama.respond(json.dumps(packet))))
            client.assert_not_called()

    def test_no_tool_execution_on_builder(self):
        with patch.object(agent,"PORT",Path("/missing/regis")), patch.object(agent.subprocess,"Popen") as run:
            for operation in [lambda:agent.shell("id",lambda:None),
                              lambda:agent.inspect("memory",None,lambda:None),
                              lambda:agent.chat(None,MESSAGES)]:
                with self.assertRaises(ValueError):
                    operation()
            run.assert_not_called()


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.g = Gateway(Path(tmp)/"test.sqlite")
        self.addCleanup(self.g.close)
        self.actions = Actions(self.g)
        self.enterContext(patch.object(agent,"require_guest"))
        self.exchange = self.enterContext(patch.object(agent,"exchange"))
        self.shell = self.enterContext(patch.object(agent,"shell",return_value="ok"))

    def ask(self):
        return agent.chat(self.actions,MESSAGES)

    def test_inspection_then_individual_review(self):
        self.exchange.side_effect = [reply("inspect",topic="gateway"),reply("shell",command="id")]
        result = self.ask()
        self.assertEqual(result["used"],["gateway"])
        p = result["plan"]
        with self.assertRaises(ValueError):
            self.actions.execute(p)
        self.shell.assert_not_called()
        self.actions.approve(p,[0])
        self.assertEqual(self.actions.execute(p)[0]["after"],"ok")
        self.assertTrue(any(e["event"]=="guest-inspect" for e in self.g.audit()))

    def test_stop_and_revoke_invalidate_approval(self):
        for purge in ("stop","permission"):
            self.exchange.return_value = reply("shell",command="id")
            p = self.ask()["plan"]
            self.actions.approve(p,[0])
            if purge=="stop":
                self.g.stop()
                self.g.resume()
            else:
                self.g.set_permission("inspect",False)
                self.g.set_permission("inspect",True)
            with self.assertRaises(ValueError):
                self.actions.execute(p)
        self.shell.assert_not_called()

    def test_schema_and_loop_limits(self):
        for item in (reply("approve",plan=1),reply("inspect",topic="memory; id"),
                     reply("shell",command="id",approved=True),reply("inspect",topic="gateway")):
            self.exchange.return_value = item
            with self.assertRaises(ValueError):
                self.ask()
        self.assertFalse(self.actions.plans())

    def test_recovery_session_revocation_is_permanent_for_old_approval(self):
        from regis import shared
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(agent,"GRANT",folder/"grant"), patch.object(agent,"PORT",folder), \
             patch.object(shared,"preview",return_value={"current":"60"}), \
             patch.object(shared,"execute") as execute:
            self.exchange.return_value = reply("kernel_setting",key="vm.swappiness",value="30")
            with self.assertRaises(ValueError):
                self.ask()
            agent.enable(self.g,True)
            p = self.ask()["plan"]
            self.assertEqual(self.actions.review(p)[0]["decision"], "admin")
            self.actions.approve(p,[0])
            agent.enable(self.g,False)
            agent.enable(self.g,True)
            with self.assertRaises(ValueError):
                self.actions.execute(p)
            self.g.stop()
            self.g.resume()
            self.assertIsNone(agent.grant(self.g._state()))
            execute.assert_not_called()

    def test_qemu_channel_and_network_boundary(self):
        from argparse import Namespace
        from updates.__main__ import qemu_options
        opts = qemu_options(Namespace(memory=4096,ollama=True,smoke_test=False,
                                       kvm=True,microphone=False),False)
        self.assertNotIn("restrict=on",opts[opts.index("-nic")+1])
        smoke_opts = qemu_options(Namespace(memory=4096,ollama=True,smoke_test=True,
                                             kvm=True,microphone=False),False)
        self.assertIn("restrict=on",smoke_opts[smoke_opts.index("-nic")+1])
        for key in ("-virtfs","-fsdev","-smb","-netdev"):
            self.assertNotIn(key,opts)
        with patch.dict("os.environ",{"REGIS_BRIDGE":"/tmp/tmpx/channel,server=on"}):
            with self.assertRaises(OSError), ollama.bridge(True):
                pass

    def test_unapproved_kernel_keys_and_values_never_reach_sysctl(self):
        from regis import shared
        with patch.object(Path,"is_char_device",return_value=True), \
             patch.object(Path,"is_file",return_value=True), patch.object(Path,"read_text",return_value="QEMU"):
            for key,value in (("kernel.core_pattern","1"),("vm.swappiness","101"),
                              ("../etc/passwd","1"),("vm.swappiness","30;id")):
                with self.assertRaises(ValueError):
                    shared.preview(dict(op="kernel_setting",key=key,value=value))
