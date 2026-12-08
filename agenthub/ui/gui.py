"""Desktop GUI (tkinter): modules, agent/model selection, workflow status, follow-up Q&A."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox

from agenthub.config import HubConfig
from agenthub.adapters import make_adapters
from agenthub.workflow import WorkflowEngine


class AgentHubGUI:
    def __init__(self, config: HubConfig, workflow_name: str, mock: bool = False):
        self.config = config
        self.workflow = config.workflow(workflow_name)
        self.adapters = make_adapters(config.agents, mock=mock)
        self.engine = WorkflowEngine(
            config, self.adapters, approval=self._approve, on_event=self._on_event
        )
        self.results = {}
        self.ui_queue = queue.Queue()
        self.approval_queue = queue.Queue()
        self.root = tk.Tk()
        self.root.title(f"AgentHub — {self.workflow.name}")
        self.root.geometry("1100x720")
        self._build_ui()
        self.root.after(50, self._pump)

    def _build_ui(self):
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")

        ttk.Label(top, text="Workflow:").pack(side="left")
        self.wf_var = tk.StringVar(value=self.workflow.name)
        wf_box = ttk.Combobox(top, textvariable=self.wf_var, values=sorted(self.config.workflows), state="readonly", width=20)
        wf_box.pack(side="left", padx=6)

        ttk.Label(top, text="Agent:").pack(side="left")
        self.agent_var = tk.StringVar(value=self.workflow.stages[0].agent)
        agent_box = ttk.Combobox(top, textvariable=self.agent_var, values=sorted(self.config.agents), state="readonly", width=14)
        agent_box.pack(side="left", padx=6)

        ttk.Label(top, text="Model:").pack(side="left")
        self.model_var = tk.StringVar(value=self.workflow.stages[0].model)
        self.model_box = ttk.Combobox(top, textvariable=self.model_var, values=self.config.agents[self.agent_var.get()].models, state="readonly", width=28)
        self.model_box.pack(side="left", padx=6)

        def refresh_models(*_):
            agent = self.agent_var.get()
            self.model_box["values"] = self.config.agents[agent].models
            if self.config.agents[agent].models:
                self.model_var.set(self.config.agents[agent].models[0])

        agent_box.bind("<<ComboboxSelected>>", refresh_models)

        self.run_btn = ttk.Button(top, text="Run workflow", command=self._run)
        self.run_btn.pack(side="left", padx=10)

        mid = ttk.Frame(self.root, padding=8)
        mid.pack(fill="both", expand=True)

        columns = ("stage", "module", "agent", "model", "status", "sec")
        self.table = ttk.Treeview(mid, columns=columns, show="headings", height=8)
        for col, width in zip(columns, (100, 120, 80, 220, 80, 60)):
            self.table.heading(col, text=col)
            self.table.column(col, width=width)
        self.table.pack(fill="x")

        self.log = scrolledtext.ScrolledText(mid, height=12, state="disabled")
        self.log.pack(fill="both", expand=True, pady=6)

        bottom = ttk.Frame(self.root, padding=8)
        bottom.pack(fill="x")
        self.question = tk.Entry(bottom)
        self.question.pack(side="left", fill="x", expand=True)
        ttk.Button(bottom, text="Ask", command=self._ask).pack(side="left", padx=6)

        for stage in self.workflow.stages:
            self.table.insert("", "end", iid=stage.id, values=(stage.id, stage.module, stage.agent, stage.model, "queued", "0"))

    def _append_log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _approve(self, stage):
        request = {"value": False, "event": threading.Event()}
        self.approval_queue.put((stage, request))
        if not request["event"].wait(timeout=120):
            return False
        return request["value"]

    def _pump(self):
        while True:
            try:
                callback = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                pass

        while True:
            try:
                stage, request = self.approval_queue.get_nowait()
            except queue.Empty:
                break
            request["value"] = bool(
                messagebox.askyesno(
                    "Approval required",
                    f"Stage {stage.id} uses permissions profile {stage.permissions!r} "
                    f"(agent={stage.agent}, model={stage.model}). Allow it to write?",
                )
            )
            request["event"].set()

        self.root.after(50, self._pump)

    def _on_event(self, event):
        self.ui_queue.put(lambda event=event: self._apply_event(event))

    def _apply_event(self, event):
        values = (event["stage"], event["module"], event["agent"], event["model"], event["state"], "")
        self.table.item(event["stage"], values=values)
        self._append_log(f"[{event['time']}] {event['stage']} -> {event['state']} {event['message']}")

    def _run(self):
        input_text = "Build the requested software in the workspace"
        self.run_btn.configure(state="disabled")
        selected = self.table.selection()
        stage_id = selected[0] if selected else self.workflow.stages[0].id
        overrides = {stage_id: self.model_var.get()}
        agent_overrides = {stage_id: self.agent_var.get()}
        threading.Thread(
            target=self._run_thread,
            args=(input_text, overrides, agent_overrides),
            daemon=True,
        ).start()

    def _run_thread(self, input_text, overrides=None, agent_overrides=None):
        try:
            self.results = self.engine.run(
                self.workflow, input_text, workdir=".",
                model_overrides=overrides, agent_overrides=agent_overrides,
            )
        except Exception as exc:
            self.ui_queue.put(
                lambda exc=exc: messagebox.showerror("Workflow error", str(exc))
            )
        finally:
            self.ui_queue.put(lambda: self.run_btn.configure(state="normal"))

    def _ask(self):
        question = self.question.get().strip()
        if not question:
            return
        stage = self.table.selection()
        stage_id = stage[0] if stage else self.workflow.stages[0].id
        self._append_log(f"Q: {question}")
        threading.Thread(
            target=self._ask_thread,
            args=(stage_id, question, self.agent_var.get(), self.model_var.get()),
            daemon=True,
        ).start()

    def _ask_thread(self, stage_id, question, agent=None, model=None):
        try:
            result = self.engine.ask(
                stage_id, question, workdir=".",
                agent=agent, model=model,
            )
            self.ui_queue.put(
                lambda result=result: self._append_log(
                    f"A: {result.output_text or result.error}"
                )
            )
        except Exception as exc:
            self.ui_queue.put(
                lambda exc=exc: self._append_log(f"error: {exc}")
            )

    def run(self):
        self.root.mainloop()


def run_gui(config: HubConfig, workflow_name: str, mock: bool = False):
    AgentHubGUI(config, workflow_name, mock=mock).run()
