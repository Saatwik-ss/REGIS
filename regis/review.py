"""Native review screen for the REGIS policy simulation."""

import sqlite3
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import GLib

if __name__ == "__main__":
    GLib.set_prgname("org.regis.Review")
from gi.repository import Gdk, Gtk

from .client import SCENARIOS, open_gateway
from .diagnostics import BUNDLE, home_usage, measure


def box(parent, vertical=False, expand=False, style=None):
    child = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else
                    Gtk.Orientation.HORIZONTAL, spacing=10)
    if style:
        child.get_style_context().add_class(style)
    parent.pack_start(child, expand, True, 0)
    return child


def label(parent, title, style=None, expand=False):
    widget = Gtk.Label(label=title, xalign=0, wrap=True)
    widget.set_max_width_chars(68)
    if style:
        widget.get_style_context().add_class(style)
    parent.pack_start(widget, expand, True, 0)
    return widget


def button(parent, title, action, style=None):
    widget = Gtk.Button(label=title, use_underline=True, valign=Gtk.Align.CENTER)
    if style:
        widget.get_style_context().add_class(style)
    widget.connect("clicked", lambda _: action())
    parent.pack_start(widget, False, False, 0)
    return widget


def check(parent, title):
    widget = Gtk.CheckButton(label=title, use_underline=True)
    parent.pack_start(widget, False, False, 0)
    return widget


def scroll(parent):
    pane = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
    parent.pack_start(pane, True, True, 0)
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_end=8)
    pane.add(content)
    return content


class Review(Gtk.Window):
    def __init__(self, gateway):
        super().__init__(title="REGIS · Action review")
        self.gateway = gateway
        self.plan = None
        self.scenario = "editor"
        self.page = "Review"
        self.busy = False
        self.disk_result = None
        self.set_default_size(784, 674)
        self.get_style_context().add_class("regis")
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9, margin=14)
        self.add(self.body)
        self.connect("key-press-event", self.key)
        self.render()
        self.watcher = GLib.timeout_add(500, self.watch)
        self.connect("destroy", lambda _: GLib.source_remove(self.watcher))

    def watch(self):
        if self.gateway.db.execute("PRAGMA data_version").fetchone()[0] != self.version:
            self.render("State changed in another window. Review the updated details.")
        return True

    def key(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def run(self, operation, page=None):
        message = ""
        try:
            operation()
            if page:
                self.page = page
        except (ValueError, sqlite3.Error) as exc:
            message = str(exc)
        self.render(message)

    def render(self, message=""):
        self.set_title("REGIS · Action review")
        self.version = self.gateway.db.execute("PRAGMA data_version").fetchone()[0]
        for child in self.body.get_children():
            child.destroy()
        state = self.gateway.status()
        stopped = state["stopped"]
        head = box(self.body)
        titles = box(head, vertical=True, expand=True)
        diagnostics = self.page == "Disk"
        label(titles, "Home disk" if diagnostics else "Action review", "heading")
        label(titles, "Local diagnostic  ·  Measured on this system" if diagnostics
              else "Simulation  ·  Changes affect sample data only", "muted")
        if stopped:
            button(head, "Stop active · Review rules", lambda: self.show_page("Rules"), "stop")
        else:
            button(head, "Emergency stop", lambda: self.run(self.gateway.stop, "Rules"), "stop")
        tabs = box(self.body)
        for page in ("Review", "Rules", "History", "Disk"):
            button(tabs, page, lambda p=page: self.show_page(p),
                   "primary" if self.page == page else None)
        label(tabs, "", expand=True)
        button(tabs, "Refresh", self.render)
        if message:
            label(self.body, message, "warning")
        self.body.pack_start(Gtk.Separator(), False, False, 0)
        if self.page == "Review":
            self.review(state)
        elif self.page == "Rules":
            self.rules(state)
        elif diagnostics:
            self.disk(state)
        else:
            self.history()
        self.show_all()

    def disk(self, state):
        evidence = home_usage()
        card = box(self.body, vertical=True, style="card")
        label(card, "Measured space", "strong")
        label(card, evidence)
        label(card, "Reserved space may be unavailable to your account.", "muted")
        model = BUNDLE / "qwen3-0.6b.gguf"
        if not model.is_file():
            label(self.body, "The optional local model is absent from this image.", "muted")
            return
        label(self.body, "Qwen3 0.6B receives only the totals above. It runs offline and unloads after answering.", "muted")
        run = button(box(self.body), "Explain with local AI", lambda: self.explain_disk(evidence, model), "primary")
        run.set_sensitive(not self.busy and not state["stopped"])
        if self.busy:
            label(self.body, "Preparing explanation…", "accent")
        elif self.disk_result:
            original, text = self.disk_result
            label(self.body, text if evidence == original else "Disk totals changed. Request a new explanation.")

    def explain_disk(self, evidence, model):
        if self.gateway.status()["stopped"] or self.busy:
            self.render()
            return
        self.busy = True
        self.render()

        def finished(text):
            self.busy = False
            self.disk_result = (evidence, text)
            if self.page == "Disk":
                self.render()

        def generate():
            try:
                result, = measure(BUNDLE / "runtime/llama-server", model, evidence, 1, 2)
                text = (result["explanation"] if result["quantities_match"] else
                        "The explanation did not match the measurements. Use the figures above.")
            except (ValueError, RuntimeError, OSError) as exc:
                text = str(exc)
            GLib.idle_add(finished, text)

        threading.Thread(target=generate).start()

    def show_page(self, page):
        self.page = page
        self.render()

    def new_request(self):
        self.plan = self.gateway.propose(SCENARIOS[self.scenario][1])

    def select_plan(self, widget):
        self.plan = int(widget.get_active_id())
        self.render()

    def review(self, state):
        toolbar = box(self.body)
        scenarios = Gtk.ComboBoxText()
        for key, (name, _) in SCENARIOS.items():
            scenarios.append(key, name)
        scenarios.set_active_id(self.scenario)
        scenarios.connect("changed", lambda c: setattr(self, "scenario", c.get_active_id()))
        toolbar.pack_start(scenarios, True, True, 0)
        button(toolbar, "New review", lambda: self.run(self.new_request)).set_sensitive(
            not state["stopped"])
        call = state["call_active"]
        button(toolbar, "End call" if call else "Start call",
               lambda: self.run(lambda: self.gateway.set_call(not call)))
        plans = self.gateway.plans()
        if not plans:
            intro = box(self.body, vertical=True, style="card")
            label(intro, "Try a request", "strong")
            label(intro, "Choose a task above and open a new review. For priority and sync changes, start a simulated call first.", "muted")
            return
        if self.plan not in plans:
            self.plan = plans[0]
        row = box(self.body)
        recent = Gtk.ComboBoxText()
        for plan in plans:
            recent.append(str(plan), f"Request {plan}")
        recent.set_active_id(str(self.plan))
        recent.connect("changed", self.select_plan)
        row.pack_start(recent, False, False, 0)
        steps = self.gateway.review(self.plan)
        states = {step["state"] for step in steps}
        pending = "pending" in states and not state["stopped"]
        if pending:
            label(row, "Select each change to approve. Other steps will be skipped.", "muted")
        content = scroll(self.body)
        choices = {}
        for step in steps:
            card = box(content, vertical=True, style="card")
            card.set_spacing(5)
            line = box(card)
            index = step["index"]
            title = step["action"]["op"].replace("_", " ").capitalize()
            decision = step["decision"]
            if pending and step["state"] == "pending" and decision != "deny":
                prefix = "_" if index < 9 else ""
                choices[index] = check(line, f"{prefix}{index + 1}. {title}")
                choices[index].set_active(decision == "auto")
            else:
                label(line, f"{index + 1}. {title}", "strong")
            label(line, "", expand=True)
            badge = {"ask": "Approval", "admin": "Administrator", "auto": "Allowed", "deny": "Blocked"}
            status = badge[decision] if step["state"] == "pending" else step["state"].capitalize()
            label(line, f"Class {step['risk']}  ·  {status}",
                  "warning" if status in ("Blocked", "Failed", "Interrupted") else "accent")
            label(card, step["effect"])
            if step["result"] or step["reason"] != "Individual approval required":
                label(card, step["result"] or step["reason"], "muted")
            label(card, step["recovery"], "muted")
            if (step["state"] == "done" and step["risk"] and not state["stopped"]
                    and step["action"]["op"] != "restart_printing"
                    and step["result"] != "Already in the requested state"):
                button(box(card), "Review undo", lambda s=step: self.undo(s))
        footer = box(self.body)
        if choices:
            admin = None
            if any(step["decision"] == "admin" for step in steps):
                admin = check(footer, "Simulate administrator consent")
            label(footer, "", expand=True)

            def approve():
                selected = [i for i, widget in choices.items() if widget.get_active()]
                if not selected:
                    raise ValueError("Select a step before approving.")
                if self.gateway.review(self.plan) != steps:
                    raise ValueError("The request changed. Review the updated details.")
                self.gateway.approve(self.plan, selected, admin=bool(admin and admin.get_active()))

            button(footer, "_Approve selected", lambda: self.run(approve), "primary")
        elif "approved" in states and not state["stopped"]:
            self.set_title("REGIS · Approved steps")
            button(footer, "Run _next step", lambda: self.run(lambda: self.gateway.step(self.plan)))
            button(footer, "Run approved steps",
                   lambda: self.run(lambda: self.gateway.execute(self.plan)), "primary")
        elif states & {"interrupted", "failed"} and not state["stopped"]:
            button(footer, "Review unfinished steps", lambda: self.run(self.retry), "primary")

    def retry(self):
        self.plan = self.gateway.retry(self.plan)

    def undo(self, step):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, text="Approve this reversal?")
        dialog.format_secondary_text(step["effect"] + "\n\n" + step["recovery"])
        shared = step["action"]["op"] in ("pause_queue", "resume_queue", "set_power")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Simulate admin approval" if shared else "Approve undo", Gtk.ResponseType.OK)
        answer = dialog.run()
        dialog.destroy()
        if answer == Gtk.ResponseType.OK:
            self.run(lambda: self.gateway.undo(self.plan, step["index"], admin=shared))

    def rules(self, state):
        stopped = state["stopped"]
        label(self.body, "Actions stopped" if stopped else "Ask before changes", "strong")
        label(self.body, "Select rules to resume. Leave all unchecked to ask before every change."
              if stopped else "These exceptions apply only to your account during a verified call.", "muted")
        content = scroll(self.body)
        choices = {}
        for action in SCENARIOS["call"][1]:
            title = "Lower build priority" if action["target"] == "build" else "Pause file sync"
            row = box(content, style="card")
            rule = next((r for r in state["rules"] if r["action"] == action), None)
            if stopped and rule:
                choices[rule["id"]] = check(row, title)
                continue
            label(row, title, "strong", expand=True)
            if rule:
                label(row, "Enabled" if rule["enabled"] else "Paused", "accent")
                if not rule["enabled"]:
                    button(row, "Enable", lambda a=action: self.run(lambda: self.gateway.add_rule(a)))
                button(row, "Remove", lambda r=rule: self.run(lambda: self.gateway.remove_rule(r["id"])))
            elif not stopped:
                button(row, "Enable rule", lambda a=action: self.run(lambda: self.gateway.add_rule(a)))
            else:
                label(row, "No saved rule", "muted")
        if stopped:
            button(box(self.body), "Lift emergency stop", lambda: self.run(
                lambda: self.gateway.resume([i for i, widget in choices.items() if widget.get_active()])),
                "primary")

    def history(self):
        content = scroll(self.body)
        entries = self.gateway.audit()
        if not entries:
            label(content, "No activity yet.", "muted")
        for entry in entries:
            card = box(content, vertical=True, style="card")
            title = entry["event"].replace("_", " ").capitalize()
            if entry["plan_id"] is not None:
                title += f"  ·  Request {entry['plan_id']}"
            label(card, title, "strong")
            label(card, str(entry["timestamp"]), "muted")
            label(card, entry["reason"])


def main():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(Path(__file__).with_suffix(".css")))
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    gateway = open_gateway()
    window = Review(gateway)
    window.connect("destroy", Gtk.main_quit)
    Gtk.main()
    gateway.close()


if __name__ == "__main__":
    main()
