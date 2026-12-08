"""Terminal UI (Textual): stage status table, live event log, model picker, follow-up Q&A."""
from __future__ import annotations

import threading

from textual.app import App, ComposeResult
from textual.screen import ModalScreen
from textual.widgets import Header, Footer, DataTable, Static, Input, Select, Button, RichLog

from agenthub.config import HubConfig
from agenthub.adapters import make_adapters
from agenthub.workflow import WorkflowEngine


class ApprovalScreen(ModalScreen[bool]):
    """Modal confirmation for a workspace-write stage."""

    def __init__(self, stage):
        super().__init__()
        self.stage = stage

    def compose(self) -> ComposeResult:
        yield Static(
            f"Approve stage {self.stage.id}?\n"
            f"agent={self.stage.agent} model={self.stage.model} "
            f"permissions={self.stage.permissions}",
            id="approval-text",
        )
        yield Button("Allow", id="allow", variant="primary")
        yield Button("Deny", id="deny")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "allow":
            self.dismiss(True)
        elif event.button.id == "deny":
            self.dismiss(False)


class AgentHubTUI(App):
    CSS = """
    DataTable { height: 10; }
    RichLog { height: 14; }
    """

    def __init__(self, config: HubConfig, workflow_name: str, mock: bool = False):
        super().__init__()
        self.config = config
        self.workflow = config.workflow(workflow_name)
        self.adapters = make_adapters(config.agents, mock=mock)
        self.engine = WorkflowEngine(
            config, self.adapters, approval=self._approve, on_event=self._on_event
        )
        self.results = {}
        self._approval_event = threading.Event()
        self._approval_value = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield Select(
            [(name, name) for name in sorted(self.config.agents)],
            prompt="Agent",
            id="agent-select",
            value=self.workflow.stages[0].agent,
        )
        yield Select(
            [(m, m) for m in self.config.agents[self.workflow.stages[0].agent].models],
            prompt="Model",
            id="model-select",
            value=self.workflow.stages[0].model,
        )
        yield Select(
            [(s.id, s.id) for s in self.workflow.stages],
            prompt="Stage",
            id="stage-select",
            value=self.workflow.stages[0].id,
        )
        yield Button("Run workflow", id="run-btn")
        yield DataTable(id="stage-table")
        yield RichLog(id="log", markup=True)
        yield Input(placeholder="Follow-up question for the selected stage", id="question")
        yield Button("Ask", id="ask-btn")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_columns(
            ("stage", "stage"),
            ("module", "module"),
            ("agent", "agent"),
            ("model", "model"),
            ("status", "status"),
            ("sec", "sec"),
        )
        for stage in self.workflow.stages:
            table.add_row(stage.id, stage.module, stage.agent, stage.model, "queued", "0", key=stage.id)

    def _on_event(self, event):
        self.app.call_from_thread(self._apply_event, event)

    def _apply_event(self, event):
        table = self.query_one(DataTable)
        try:
            table.update_cell(event["stage"], "status", event["state"])
            table.update_cell(event["stage"], "sec", "0")
            table.update_cell(event["stage"], "agent", event["agent"])
            table.update_cell(event["stage"], "model", event["model"])
        except Exception:
            table.add_row(event["stage"], event["module"], event["agent"], event["model"], event["state"], "0", key=event["stage"])
        self.query_one(RichLog).write(f"[{event['time']}] {event['stage']} -> {event['state']} {event['message']}")

    def _approve(self, stage) -> bool:
        self._approval_value = False
        self._approval_event.clear()

        def callback(result):
            self._approval_value = bool(result)
            self._approval_event.set()

        self.app.call_from_thread(
            self.app.push_screen,
            ApprovalScreen(stage),
            callback,
        )
        if not self._approval_event.wait(timeout=120):
            return False
        return self._approval_value

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "agent-select":
            models = self.config.agents[str(event.value)].models
            self.query_one("#model-select", Select).set_options([(m, m) for m in models])
            if models:
                self.query_one("#model-select", Select).value = models[0]

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "run-btn":
            self.run_workflow()
        elif event.button.id == "ask-btn":
            self.ask_question()

    def run_workflow(self):
        self.query_one("#run-btn", Button).disabled = True
        self.query_one(RichLog).write("Running workflow...")
        stage_id = str(self.query_one("#stage-select", Select).value)
        agent = str(self.query_one("#agent-select", Select).value)
        model = str(self.query_one("#model-select", Select).value)
        def worker():
            try:
                self.results = self.engine.run(
                    self.workflow,
                    "Build the requested software in the workspace",
                    workdir=".",
                    model_overrides={stage_id: model},
                    agent_overrides={stage_id: agent},
                )
            except Exception as exc:
                self.app.call_from_thread(self.query_one(RichLog).write, f"error: {exc}")
            finally:
                self.app.call_from_thread(lambda: setattr(self.query_one("#run-btn", Button), "disabled", False))
        import threading
        threading.Thread(target=worker, daemon=True).start()

    def ask_question(self):
        question = self.query_one("#question", Input).value.strip()
        if not question:
            return
        stage = str(self.query_one("#stage-select", Select).value)
        agent = str(self.query_one("#agent-select", Select).value)
        model = str(self.query_one("#model-select", Select).value)
        self.query_one(RichLog).write(f"Q: {question}")
        def worker():
            try:
                result = self.engine.ask(stage, question, workdir=".", agent=agent, model=model)
                self.app.call_from_thread(self.query_one(RichLog).write, f"A: {result.output_text or result.error}")
            except Exception as exc:
                self.app.call_from_thread(self.query_one(RichLog).write, f"error: {exc}")
        import threading
        threading.Thread(target=worker, daemon=True).start()


def run_tui(config: HubConfig, workflow_name: str, mock: bool = False):
    AgentHubTUI(config, workflow_name, mock=mock).run()
