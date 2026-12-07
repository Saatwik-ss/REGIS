"""Offline conversation and explicit review of real operations."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading

from gi.repository import GLib

GLib.set_prgname("org.regis.Assistant")
from .review import Gtk, Gdk, box, button, check, label, scroll
from .actions import Actions
from .client import open_gateway
from .diagnostics import BUNDLE, home_usage, loaded, request
from . import work, agent, shared
import subprocess


TASKS = {
    "move_file": "Move a file", "lower_priority": "Lower build priority",
    "pause_service": "Pause a personal service", "install_app": "Install an app",
    "update_app": "Update an app", "remove_app": "Remove an app",
    "pause_queue": "Pause a print queue", "resume_queue": "Resume a print queue",
    "restart_printing": "Restart printing", "set_power": "Change power profile",
    "set_default": "Choose the plain-text editor",
}


def conversation(messages):
    """Build alternating user/assistant history for model inference without UI prefixes or failed turns."""
    paired = []
    for item in messages[:-1]:
        if item["role"] == "user" and not (paired and paired[-1]["role"] == "user"):
            paired.append(dict(role="user", content=item["content"]))
        elif item["role"] == "assistant" and paired and paired[-1]["role"] == "user":
            paired.append(dict(role="assistant", content=item["content"]))
    if paired and paired[-1]["role"] == "user":
        paired.pop()
    latest = dict(role="user", content=messages[-1]["content"])
    return [*paired[-2:], latest]


def ask(messages, on_start=None):
    cls_schema = {"type": "object", "properties": {"task": {"enum": ["none", *TASKS]}},
                  "required": ["task"], "additionalProperties": False}
    cls_instruction = ("Classify the user's request into one REGIS task ID, or 'none' for greetings, "
                       "questions, or unsupported requests.\n"
                       + "\n".join(f"- {k}: {v}" for k, v in TASKS.items()))
    latest = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    with loaded(BUNDLE / "runtime/llama-server", BUNDLE / "qwen3-0.6b.gguf", 2,
                on_start=on_start) as (address, _):
        cls_body = {"temperature": 0, "cache_prompt": False, "max_tokens": 24,
                    "messages": [{"role": "system", "content": cls_instruction},
                                 {"role": "user", "content": latest}],
                    "response_format": {"type": "json_schema", "json_schema": {
                        "name": "task_choice", "schema": cls_schema, "strict": True}}}
        cls_res = request(address, "POST", "/v1/chat/completions", json.dumps(cls_body))
        task = json.loads(cls_res["choices"][0]["message"]["content"]).get("task")
        if task not in ["none", *TASKS]:
            raise ValueError("Incomplete model response. Try a shorter question.")
        if task in TASKS:
            chat_instruction = (
                f"You are the REGIS Assistant running offline. The user wants to {TASKS[task].lower()}. "
                f"Reply in 1 short sentence telling them to click the '{TASKS[task]}' button below to review and run it; "
                "do not claim you already performed the change or repeat earlier answers.")
        else:
            chat_instruction = (
                "You are the REGIS Assistant running offline in a Debian Linux VM. "
                "Answer the user's latest message directly and concisely in 1-2 short sentences without repeating earlier answers. "
                "You cannot run commands, read logs, or edit files directly; only suggest the 'Move a file', 'Install an app', "
                "printer, power, or text-editor action buttons when asked. "
                "If disk, memory, or CPU numbers are not in the user's message, tell them to enable the measurements checkbox below.")
        chat_body = {"temperature": 0.2, "repeat_penalty": 1.15, "presence_penalty": 0.3,
                     "cache_prompt": False, "max_tokens": 180,
                     "messages": [{"role": "system", "content": chat_instruction}, *messages]}
        chat_res = request(address, "POST", "/v1/chat/completions", json.dumps(chat_body))
    raw_answer = chat_res["choices"][0]["message"]["content"]
    answer = re.sub(r"^(?:<think>)?.*?</think>\s*", "", raw_answer, count=1, flags=re.DOTALL).strip()
    if not answer or "<think>" in answer or answer.lower() in ("none", "null", "n/a"):
        raise ValueError("Incomplete model response. Try a shorter question.")
    return {"task": task, "answer": answer}


def selector(row, options):
    menu = Gtk.ComboBoxText()
    for option in options:
        menu.append_text(option)
    menu.set_active(0)
    row.pack_start(menu, True, True, 0)
    return menu


class Assistant(Gtk.Window):
    def __init__(self, gateway):
        super().__init__(title="REGIS · Assistant")
        self.set_default_size(820, 570)
        self.get_style_context().add_class("regis")
        self.gateway = gateway
        self.actions = Actions(gateway)
        work.setup(gateway)
        self.page = "Changes" if "--changes" in sys.argv else "Ask"
        self.plan = None
        self.queue = []
        self.messages = []
        self.suggestion = None
        self.draft = ""
        self.online = agent.PORT.exists()
        self.busy = ""
        self.process = None
        self.cancelled = False
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=18)
        self.add(self.body)
        self.render()
        self.watch = GLib.timeout_add(300, self.watch_stop)
        self.connect("destroy", self.closed)

    def closed(self, *_):
        GLib.source_remove(self.watch)
        self.cancel()
        Gtk.main_quit()

    def watch_stop(self):
        if self.gateway._state()["epoch"] != self.epoch or self.gateway.status()["stopped"] != self.stopped:
            self.cancel()
            self.render("Emergency control changed.")
        return True

    def cancel(self):
        self.cancelled = True
        if self.process is not None:
            self.process.terminate()

    def run(self, action):
        try:
            action()
            self.render()
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.render(str(exc))

    def background(self, title, action, success):
        if self.busy:
            return
        self.busy = title
        self.cancelled = False
        self.render()

        def finish(result, error):
            self.process = None
            self.busy = ""
            if self.cancelled:
                self.render("Stopped. Check the review for any completed changes.")
            elif error:
                self.render(error)
            else:
                self.run(lambda: success(result))

        def worker():
            try:
                with closing(open_gateway()) as gateway:
                    result = action(Actions(gateway))
                GLib.idle_add(finish, result, "")
            except Exception as exc:
                GLib.idle_add(finish, None, str(exc))

        threading.Thread(target=worker).start()

    def show_page(self, page):
        self.page = page
        self.render()

    def stop(self):
        self.cancel()
        self.gateway.stop()
        self.page = "Controls"

    def render(self, error=""):
        self.set_title("REGIS · Assistant")
        for child in self.body.get_children():
            child.destroy()
        state = self.gateway._state()
        self.stopped, self.epoch = state["stopped"], state["epoch"]
        row = box(self.body)
        label(row, "REGIS Assistant", "heading", True)
        if self.stopped:
            button(row, "Stop active", lambda: self.show_page("Controls"), "stop")
        else:
            button(row, "Emergency stop", lambda: self.run(self.stop), "stop")
        row = box(self.body)
        for page in ("Ask", "Changes", "Controls", "Activity"):
            button(row, page, lambda p=page: self.show_page(p),
                   "primary" if page == self.page else None)
        if error:
            label(self.body, error, "warning")
        if self.busy:
            status = box(self.body)
            label(status, self.busy, "accent", True)
            if self.busy.startswith("Answering"):
                button(status, "Cancel", self.cancel)
        match self.page:
            case "Ask": self.chat()
            case "Changes": self.changes()
            case "Controls": self.controls(state)
            case "Activity":
                pane = scroll(self.body)
                for event in self.gateway.audit():
                    card = box(pane, True, style="card")
                    label(card, event["timestamp"] + "   " + event["event"], "accent")
                    label(card, event["reason"])
        self.show_all()

    def chat(self):
        present = (BUNDLE / "qwen3-0.6b.gguf").exists()
        if agent.PORT.exists() and present:
            menu = selector(box(self.body), ["Ollama · Qwen3 4B", "Offline · Qwen3 0.6B"])
            menu.set_active(0 if self.online else 1)
            menu.set_sensitive(not self.busy)
            def switch(c):
                self.online = c.get_active()==0
                self.messages.clear()
                self.suggestion = None
                self.render()
            menu.connect("changed", switch)
        label(self.body, "Local Windows Ollama receives your chat and requested guest observations. Commands require review."
              if self.online else ("Offline · Qwen3 0.6B" if present else "Model omitted. Relaunch with --choose-model."), "muted")
        if self.stopped:
            label(self.body, "Emergency stop blocks Send. Open Controls to lift it. Your draft stays here.", "warning")
        pane = scroll(self.body)
        if not self.messages:
            card = box(pane, True, style="card")
            label(card, "Ask about your computer", "strong")
            label(card, "Try “How much disk space is available?” with measurements enabled, or “Help me move a file.”")
            label(card, "Answers can be inaccurate. You choose the targets and approve every change.", "muted")
        for message in self.messages[-6:]:
            card = box(pane, True, style="card")
            label(card, "You" if message["role"] == "user" else "Local AI", "accent")
            inspected = "Inspected " + ", ".join(message["used"]) + "\n" if message.get("used") else ""
            label(card, inspected + message["content"]).set_selectable(True)
        if self.suggestion in TASKS:
            button(box(self.body), TASKS[self.suggestion] + "…",
                   lambda: self.form(self.suggestion)).set_sensitive(not self.stopped and not self.busy)
        attach = check(self.body, "Include disk, available memory and CPU load measurements")
        row = box(self.body)
        prompt = Gtk.Entry(text=self.draft, placeholder_text="Ask a question or describe a change", max_length=500)
        prompt.connect("changed", lambda e: setattr(self,"draft",e.get_text()))
        row.pack_start(prompt, True, True, 0)

        def send():
            question = prompt.get_text().strip()
            if not question or not enabled or self.busy or self.gateway.status()["stopped"]:
                return
            self.draft = ""
            if attach.get_active():
                available = next(s for s in Path("/proc/meminfo").read_text().splitlines()
                                 if s.startswith("MemAvailable:"))
                question += f"\n{home_usage()} {available}. One-minute load: {os.getloadavg()[0]:.2f}."
            self.messages.append(dict(role="user", content=question))
            self.suggestion = None

            def started(process):
                self.process = process
                if self.cancelled:
                    process.terminate()

            def receive(output):
                self.messages.append(dict(role="assistant", content=output["answer"],
                                          used=output.get("used", [])))
                self.suggestion = output["task"]
                if "plan" in output:
                    self.select(output["plan"])

            history = conversation(self.messages)
            self.background("Answering locally…", lambda a: agent.chat(a, history, lambda: self.cancelled)
                            if self.online else ask(history, started), receive)

        enabled = (self.online or present) and not self.busy and not self.stopped
        button(row, "Send", send, "primary").set_sensitive(enabled)
        prompt.connect("activate", lambda _: send())
        prompt.grab_focus()
        adjustment = pane.get_parent().get_parent().get_vadjustment()
        adjustment.connect("changed", lambda a: a.set_value(a.get_upper()))

    def form(self, op):
        dialog = Gtk.Dialog(title=TASKS[op], transient_for=self, modal=True)
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Add to review", Gtk.ResponseType.OK)
        area = dialog.get_content_area()
        area.set_border_width(16)
        area.set_spacing(10)
        action = {"op": op}
        fields = {}
        if op == "move_file":
            for key, title, kind in (("source", "File", Gtk.FileChooserAction.OPEN),
                                     ("destination", "Destination folder", Gtk.FileChooserAction.SELECT_FOLDER)):
                label(area, title)
                chooser = Gtk.FileChooserButton(title=title, action=kind)
                area.add(chooser)
                fields[key] = chooser.get_filename
        elif op in work.CONTROLS:
            label(area, "Choose a personal job during a verified REGIS call.")
            label(area, "Start one from the terminal with regis work run NAME COMMAND.")
            fields["unit"] = selector(area, work.jobs()).get_active_text
        elif op == "set_default":
            from gi.repository import Gio
            ids = {app.get_id() for app in Gio.AppInfo.get_all_for_type("text/plain") if app.get_id()}
            ids.update(item["ref"].split("/")[1] + ".desktop" for item in self.queue
                       if item["op"] == "install_app" and item["ref"].startswith("app/"))
            label(area, "Open plain-text files with")
            fields["desktop"] = selector(area, sorted(ids)).get_active_text
        elif op.endswith("_app"):
            label(area, "Configured Flatpak user remote and application ID")
            for key, value in (("remote", "flathub"), ("ref", "")):
                entry = Gtk.Entry(text=value, placeholder_text="org.example.App")
                area.add(entry)
                fields[key] = entry.get_text
        elif op.endswith("_queue"):
            import cups
            try:
                fields["queue"] = selector(area, cups.Connection().getPrinters()).get_active_text
            except RuntimeError as exc:
                dialog.destroy()
                self.render(str(exc))
                return
        elif op == "set_power":
            fields["profile"] = selector(area, ["balanced", "power-saver", "performance"]).get_active_text
        else:
            label(area, "Restarting printing can interrupt jobs on every printer.")
        dialog.show_all()
        accepted = dialog.run() == Gtk.ResponseType.OK
        if accepted:
            action.update({key: read() for key, read in fields.items()})
        dialog.destroy()
        if not accepted:
            return
        if not all(action.values()):
            self.render("Choose a value for every field.")
            return
        if op == "move_file":
            action["destination"] = str(Path(action["destination"]) / Path(action["source"]).name)
        if "ref" in action and "/" not in action["ref"]:
            action["ref"] = "app/" + action["ref"] + "/x86_64/stable"
        self.queue.append(action)
        self.show_page("Changes")

    def select(self, plan):
        self.queue.clear()
        self.plan = plan
        self.page = "Changes"

    def changes(self):
        label(self.body, "Changes here affect this computer. Select each step you approve.", "muted")
        row = box(self.body)
        menu = selector(row, TASKS.values())
        button(row, "Add step…", lambda: self.form(list(TASKS)[menu.get_active()]))
        row.set_sensitive(not self.stopped and not self.busy)
        if self.queue:
            pane = scroll(self.body)
            for i, action in enumerate(self.queue):
                line = box(pane, style="card")
                label(line, TASKS[action["op"]] + "   " + " · ".join(list(action.values())[1:]), expand=True)
                button(line, "Remove", lambda n=i: self.run(lambda: self.queue.pop(n)))
            pane.set_sensitive(not self.busy)
            button(box(self.body), "Preview changes", lambda: self.background(
                "Checking effects…", lambda a: a.propose(self.queue), self.select),
                "primary").set_sensitive(not self.busy and not self.stopped)
            return
        plans = self.actions.plans()
        if not plans:
            return
        if self.plan not in plans:
            self.plan = plans[0]
        plan = self.plan
        recent = selector(box(self.body), [f"Review {p}" for p in plans])
        recent.set_active(plans.index(plan))
        recent.connect("changed", lambda c: self.run(lambda: self.select(plans[c.get_active()])))
        pane = scroll(self.body)
        rows = self.actions.review(plan)
        states = {r["state"] for r in rows}
        choices = {}
        for row in rows:
            index, action = row["index"], row["action"]
            card = box(pane, True, style="card")
            if row["state"] == "pending" and row["decision"] != "deny":
                key = "_" if index < 9 else ""
                title = (TASKS | shared.ADMIN).get(action["op"], "Run guest shell command")
                choices[index] = check(card, f"{key}{index + 1}. {title}")
            label(card, f"Class {row['risk']} · {row['state']} · {row['reason']}", "accent")
            label(card, row["effect"]).set_selectable(True)
            if row["result"]:
                label(card, str(row["result"]))
            if action["op"] == "shell" and row["state"] == "done":
                label(card, row["after"] or "Exit 0 · No output").set_selectable(True)
            label(card, row["recovery"], "muted")
            details = Gtk.Expander(label="Affected resources and current state")
            details.add(Gtk.Label(label=json.dumps(row["preview"], indent=2, ensure_ascii=False),
                                  wrap=True, wrap_mode=2, selectable=True, xalign=0))
            card.add(details)
            if row["state"] == "done" and action["op"] not in (*work.CONTROLS, "restart_printing", "shell",
                                                               "terminate_process","repair_terminal"):
                button(box(card), "Review undo", lambda n=index: self.background(
                    "Preparing undo…", lambda a: a.undo(plan, n), self.select))
        pane.set_sensitive(not self.busy and not self.stopped)
        footer = box(self.body)
        footer.set_sensitive(not self.busy and not self.stopped)
        if choices:
            def approve():
                selected = [i for i, item in choices.items() if item.get_active()]
                if not selected:
                    raise ValueError("Select at least one change.")
                self.actions.approve(plan, selected)

            button(footer, "_Approve selected", lambda: self.run(approve), "primary")
        if "approved" in states:
            self.set_title("REGIS · Approved steps")
            button(footer, "Ru_n approved steps", lambda: self.background(
                "Running approved steps…", lambda a: a.execute(plan), lambda _: self.select(plan)), "primary")
        if states & {"failed", "interrupted", "uncertain", "running"}:
            button(footer, "Review remaining work", lambda: self.background(
                "Checking outcomes…", lambda a: a.retry(plan), self.select))

    def controls(self, state):
        pane = scroll(self.body)
        if agent.PORT.exists():
            button(box(pane), "Open clean guest terminal", lambda:self.run(self.rescue))
            if not self.stopped:
                recovery = check(pane, "Guest recovery · require password for each change")
                recovery.set_active(bool(agent.grant(state)))
                recovery.connect("toggled", lambda c:self.run(lambda:agent.enable(self.gateway,c.get_active())))
                label(pane,"Force-stop a personal process, restore Foot, or tune guest memory reclamation. "
                       "Recovery permission expires on emergency stop or reboot.", "muted")
                if recovery.get_active():
                    button(box(pane), "Review terminal repair", lambda:self.background(
                        "Checking terminal…", lambda a:a.propose([dict(op="repair_terminal")]),self.select))
        label(pane, "Saved rules for verified REGIS calls", "strong")
        enabled = []
        for rule in work.rules(self.gateway):
            row = box(pane, style="card")
            title = TASKS[rule["op"]] + " · " + rule["unit"]
            if self.stopped:
                enabled.append((check(row, title), rule))
            else:
                label(row, title + (" · Enabled" if rule["enabled"] else " · Paused"), expand=True)
                button(row, "Remove", lambda r=rule: self.run(lambda: work.forget(self.gateway, r["unit"])))
        if self.stopped:
            def resume():
                self.gateway.resume()
                for item, rule in enabled:
                    if item.get_active():
                        work.save_rule(self.gateway, rule["unit"], rule["op"])
            label(pane, "Only checked rules resume. Unfinished changes need a fresh review.")
            button(box(pane), "Lift emergency stop", lambda: self.run(resume), "primary")
            return
        for unit in work.jobs():
            row = box(pane, True, style="card")
            label(row, unit)
            for op in work.CONTROLS:
                if op == "pause_service" and not unit.endswith(".service"):
                    continue
                button(box(row), "Allow during calls · " + TASKS[op],
                       lambda u=unit, o=op: self.run(lambda: work.save_rule(self.gateway, u, o)))
            button(box(row), "Restore now", lambda u=unit: self.run(lambda: work.restore(self.gateway, u)))
        label(pane, "Permitted changes", "strong")
        for op, title in {**TASKS, "inspect":"Guest inspection and reviewed commands"}.items():
            if op in ("remove_app", "update_app"):
                continue
            item = check(pane, "Manage user apps" if op == "install_app" else title)
            item.set_active(state["permissions"][op])
            item.connect("toggled", lambda c, o=op: self.run(
                lambda: self.gateway.set_permission(o, c.get_active())))
        row = box(pane)
        label(row, "Keep activity and undo records (days)")
        days = Gtk.SpinButton.new_with_range(1, 3650, 1)
        days.set_value(state["retention_days"])
        row.add(days)
        button(row, "Apply", lambda: self.run(lambda: self.gateway.set_retention(days.get_value_as_int())))


    @staticmethod
    def rescue():
        agent.require_guest()
        subprocess.Popen(["/usr/libexec/regis-foot","--config=/dev/null",
                          "/bin/bash","--noprofile","--norc"],start_new_session=True)


def main():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(Path(__file__).with_name("review.css")))
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    with closing(open_gateway()) as gateway:
        window = Assistant(gateway)
        window.present()
        Gtk.main()


if __name__ == "__main__":
    main()
