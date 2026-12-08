"""Workflow execution engine with status events, permissions and follow-up Q&A."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from agenthub.config import HubConfig, Stage, Workflow
from agenthub.adapters import Adapter, ProcessResult


@dataclass
class StageResult:
    stage_id: str
    module: str
    agent: str
    model: str
    status: str = "queued"
    started: Optional[str] = None
    ended: Optional[str] = None
    duration_s: float = 0.0
    output_path: Optional[str] = None
    output_text: str = ""
    error: str = ""
    command: List[str] = field(default_factory=list)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class WorkflowEngine:
    def __init__(
        self,
        config: HubConfig,
        adapters: Dict[str, Adapter],
        approval: Optional[Callable[[Stage], bool]] = None,
        on_event: Optional[Callable[[dict], None]] = None,
        max_workers: int = 4,
        continue_on_error: bool = False,
    ):
        self.config = config
        self.adapters = adapters
        self.approval = approval
        self.on_event = on_event or (lambda event: None)
        self.max_workers = max_workers
        self.continue_on_error = continue_on_error
        self.results: Dict[str, StageResult] = {}

    def _emit(self, stage: Stage, state: str, message: str = "") -> None:
        self.on_event(
            {
                "type": "status",
                "stage": stage.id,
                "module": stage.module,
                "agent": stage.agent,
                "model": stage.model,
                "state": state,
                "message": message,
                "time": _now(),
            }
        )

    def _render_prompt(self, stage: Stage, input_text: str) -> str:
        context_parts = []
        for dep in stage.depends_on:
            dep_result = self.results.get(dep)
            if dep_result and dep_result.output_text:
                context_parts.append(f"--- {dep} ---\n{dep_result.output_text}")
        context = "\n\n".join(context_parts)
        prompt = stage.prompt.replace("{{input}}", input_text).replace("{{context}}", context)
        if "{{context}}" not in stage.prompt and context:
            prompt += f"\n\nContext from previous stages:\n{context}"
        return prompt

    def _run_stage(self, stage: Stage, input_text: str, workdir: Optional[str], timeout: int) -> StageResult:
        result = StageResult(
            stage_id=stage.id,
            module=stage.module,
            agent=stage.agent,
            model=stage.model,
        )
        profile = self.config.permissions[stage.permissions]
        self._emit(stage, "running", f"permissions={profile.name}")

        if profile.approval == "confirm" and self.approval is not None:
            if not self.approval(stage):
                result.status = "skipped"
                result.error = "approval refused"
                result.started = result.ended = _now()
                self._emit(stage, "skipped", result.error)
                return result

        adapter = self.adapters.get(stage.agent)
        if adapter is None:
            result.status = "failed"
            result.error = f"no adapter for {stage.agent}"
            result.started = result.ended = _now()
            self._emit(stage, "failed", result.error)
            return result

        prompt = self._render_prompt(stage, input_text)
        result.started = _now()
        start = datetime.now()
        target = Path(workdir or ".") / stage.output if (stage.output and profile.workspace_write) else None
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.unlink(missing_ok=True)
        proc: ProcessResult = adapter.run(
            prompt=prompt,
            model=stage.model,
            tools=profile.allowed_tools,
            workdir=workdir,
            timeout=timeout,
            workspace_write=profile.workspace_write,
        )
        result.command = proc.command
        result.ended = _now()
        result.duration_s = (datetime.now() - start).total_seconds()
        result.output_text = proc.stdout

        if proc.ok:
            result.status = "done"
        else:
            result.status = "failed"
            result.error = proc.stderr or f"exit code {proc.returncode}"

        if target is not None:
            if target.exists() and target.stat().st_size > 0:
                result.output_text = target.read_text(encoding="utf-8")
            elif proc.stdout.strip():
                target.write_text(proc.stdout, encoding="utf-8")
                result.output_text = proc.stdout
            else:
                result.output_text = ""
                result.error = (result.error + " " if result.error else "") + "empty output artifact"
            result.output_path = str(target)
        # read-only stages keep output_text in memory and never write workspace files

        self._emit(stage, result.status, result.output_path or result.error)
        return result

    def run(
        self,
        workflow: Workflow,
        input_text: str,
        workdir: Optional[str] = None,
        timeout: int = 120,
        model_overrides: Optional[Dict[str, str]] = None,
        agent_overrides: Optional[Dict[str, str]] = None,
    ) -> Dict[str, StageResult]:
        stages = [replace(s) for s in workflow.stages]
        pending = {s.id: s for s in stages}
        self.results = {}
        overrides = model_overrides or {}
        agent_overrides = agent_overrides or {}

        if model_overrides or agent_overrides:
            for stage in stages:
                if stage.id in overrides:
                    stage.model = overrides[stage.id]
                if stage.id in agent_overrides:
                    stage.agent = agent_overrides[stage.id]

        while pending:
            ready = [
                s for s in pending.values()
                if all(dep in self.results for dep in s.depends_on)
            ]
            if not ready:
                raise ValueError(f"workflow {workflow.name}: unresolved dependencies")

            blocked = [
                s for s in ready
                if any(self.results[d].status in ("failed", "skipped") for d in s.depends_on)
            ]
            for stage in blocked:
                result = StageResult(
                    stage_id=stage.id,
                    module=stage.module,
                    agent=stage.agent,
                    model=stage.model,
                    status="skipped",
                    error="dependency failed",
                    started=_now(),
                    ended=_now(),
                )
                self.results[stage.id] = result
                self._emit(stage, "skipped", result.error)
                pending.pop(stage.id)

            runnable = [s for s in ready if s.id not in self.results]
            groups: Dict[str, List[Stage]] = defaultdict(list)
            for stage in runnable:
                groups[stage.parallel_group or stage.id].append(stage)

            for group in groups.values():
                if len(group) == 1:
                    stage = group[0]
                    self.results[stage.id] = self._run_stage(stage, input_text, workdir, timeout)
                    pending.pop(stage.id)
                else:
                    with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                        futures = {
                            pool.submit(self._run_stage, s, input_text, workdir, timeout): s
                            for s in group
                        }
                        for fut, stage in futures.items():
                            self.results[stage.id] = fut.result()
                            pending.pop(stage.id)

            if any(r.status == "failed" for r in self.results.values()) and not self.continue_on_error:
                # mark remaining as skipped
                for stage in list(pending.values()):
                    self.results[stage.id] = StageResult(
                        stage_id=stage.id,
                        module=stage.module,
                        agent=stage.agent,
                        model=stage.model,
                        status="skipped",
                        error="earlier stage failed",
                        started=_now(),
                        ended=_now(),
                    )
                    self._emit(stage, "skipped", "earlier stage failed")
                pending.clear()

        return self.results

    def ask(
        self,
        stage_id: str,
        question: str,
        workdir: Optional[str] = None,
        timeout: int = 120,
        agent: Optional[str] = None,
        model: Optional[str] = None,
    ) -> StageResult:
        stage = next((s for wf in self.config.workflows.values() for s in wf.stages if s.id == stage_id), None)
        if stage is None:
            raise ValueError(f"unknown stage {stage_id!r}")
        profile = self.config.permissions[stage.permissions]
        stage = replace(stage)
        if agent:
            stage.agent = agent
        if model:
            stage.model = model
        adapter = self.adapters.get(stage.agent)
        if adapter is None:
            return StageResult(stage_id=stage.id, module=stage.module, agent=stage.agent,
                               model=stage.model, status="failed", error="no adapter")
        context = "\n\n".join(
            r.output_text for r in self.results.values() if r.output_text
        )
        prompt = f"Follow-up question for stage {stage.id}:\n{question}\n\nContext:\n{context}"
        start = datetime.now()
        proc = adapter.run(
            prompt, stage.model, profile.allowed_tools, workdir, timeout,
            workspace_write=profile.workspace_write,
        )
        result = StageResult(
            stage_id=stage.id,
            module=stage.module,
            agent=stage.agent,
            model=stage.model,
            status="done" if proc.ok else "failed",
            started=_now(),
            ended=_now(),
            duration_s=(datetime.now() - start).total_seconds(),
            output_text=proc.stdout,
            error=proc.stderr or ("" if proc.ok else f"exit code {proc.returncode}"),
            command=proc.command,
        )
        return result
