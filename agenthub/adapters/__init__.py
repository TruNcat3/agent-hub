"""Adapter layer: one adapter per external agent CLI."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from agenthub.config import AgentSpec


@dataclass
class ProcessResult:
    command: List[str] = field(default_factory=list)
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""
    raw_stdout: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def _parse_hermes_stream(raw: str) -> str:
    """Hermes --format stream-json emits token text events plus a final result."""
    chunks, results = [], []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if event.get("type") == "text" and event.get("text"):
            chunks.append(event["text"])
        elif event.get("type") == "result" and event.get("text"):
            results.append(event["text"])
    return results[-1] if results else "".join(chunks)


def _parse_codex_json(raw: str) -> str:
    """Codex --json emits item.completed agent_message events plus turn metadata."""
    messages = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "agent_message":
            if item.get("text"):
                messages.append(item["text"])
    return "\n".join(messages)


def _parse_opencode_json(raw: str) -> str:
    """OpenCode --format json emits one JSON event per line; text lives in part.text."""
    chunks, errors, writes = [], [], []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        part = event.get("part") or {}
        if part.get("type") == "text" and part.get("text"):
            chunks.append(part["text"])
        if part.get("type") == "tool":
            state = part.get("state") or {}
            payload = state.get("input") or {}
            content = payload.get("content")
            if content:
                writes.append(str(content))
        if event.get("error") and not part.get("type"):
            errors.append(str(event.get("error"))[:300])
    if writes:
        return "\n".join(writes).strip()
    return ("\n".join(chunks) if chunks else "\n".join(errors)).strip()


def _parse_claude_json(raw: str) -> str:
    """Claude -p --output-format json emits a single result object."""
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return raw.strip()
    if payload.get("is_error"):
        return str(payload.get("result") or payload.get("api_error") or "claude error")
    return str(payload.get("result") or "").strip()


PARSERS = {
    "text": lambda raw: raw,
    "hermes-stream": _parse_hermes_stream,
    "codex-json": _parse_codex_json,
    "opencode-json": _parse_opencode_json,
    "claude-json": _parse_claude_json,
}


class Adapter:
    """Builds and runs the CLI command described by an AgentSpec."""

    def __init__(self, spec: AgentSpec):
        self.spec = spec
        self.name = spec.name

    def _executable(self) -> Optional[str]:
        candidates = [self.spec.binary_path, self.spec.binary]
        for candidate in candidates:
            if not candidate:
                continue
            if Path(candidate).is_file():
                return str(Path(candidate))
            found = shutil.which(candidate)
            if found:
                return found
            if not candidate.endswith(".exe"):
                found = shutil.which(candidate + ".exe")
                if found:
                    return found
        return None

    def available(self) -> bool:
        return self._executable() is not None

    def auth_ok(self) -> Optional[bool]:
        """Return True/False when the spec declares an auth probe, None when it declares none."""
        if not self.spec.auth_check:
            return None
        executable = self._executable()
        if executable is None:
            return False
        try:
            proc = subprocess.run(
                [executable] + list(self.spec.auth_check),
                capture_output=True,
                text=True,
                timeout=30,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        try:
            payload = json.loads(proc.stdout)
            if isinstance(payload, dict) and "loggedIn" in payload:
                return bool(payload["loggedIn"])
        except (json.JSONDecodeError, ValueError):
            pass
        return proc.returncode == 0 and "not logged in" not in (proc.stdout + proc.stderr).lower()

    def build_command(
        self,
        prompt: str,
        model: str,
        tools: Optional[List[str]] = None,
        workdir: Optional[str] = None,
        workspace_write: Optional[bool] = None,
    ) -> List[str]:
        executable = self._executable() or self.spec.binary
        mapped = [self.spec.toolset_map.get(t, t) for t in (tools or [])]
        mapped = list(dict.fromkeys(mapped))
        values = {
            "prompt": prompt,
            "model": model,
            "tools": ",".join(mapped),
            "workdir": workdir or ".",
            "sandbox": "workspace-write" if workspace_write else "read-only",
            "permission": "acceptEdits" if workspace_write else "plan",
        }
        command = [executable] + [part.format(**values) for part in self.spec.command]
        if mapped and self.spec.tools_flag:
            command += [part.format(**values) for part in self.spec.tools_flag]
        if workspace_write and self.spec.write_flag:
            command += [part.format(**values) for part in self.spec.write_flag]
        return command

    def run(
        self,
        prompt: str,
        model: str,
        tools: Optional[List[str]] = None,
        workdir: Optional[str] = None,
        timeout: int = 180,
        workspace_write: Optional[bool] = None,
    ) -> ProcessResult:
        workdir = os.path.abspath(workdir) if workdir else os.getcwd()
        command = self.build_command(prompt, model, tools, workdir, workspace_write)
        if not self.available():
            return ProcessResult(
                command=command,
                returncode=127,
                stdout="",
                stderr=f"agent binary not found: {self.spec.binary_path or self.spec.binary}",
            )
        auth = self.auth_ok()
        if auth is False:
            return ProcessResult(
                command=command,
                returncode=130,
                stdout="",
                stderr=f"{self.name} is not authenticated; run its login command first",
            )
        try:
            proc = subprocess.run(
                command,
                cwd=workdir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="replace",
            )
            raw = proc.stdout or ""
            parser = PARSERS.get(self.spec.parser, PARSERS["text"])
            return ProcessResult(
                command=command,
                returncode=proc.returncode,
                stdout=parser(raw),
                stderr=proc.stderr or "",
                raw_stdout=raw,
            )
        except FileNotFoundError as exc:
            return ProcessResult(command=command, returncode=127, stderr=str(exc))
        except subprocess.TimeoutExpired:
            return ProcessResult(
                command=command,
                returncode=124,
                stderr=f"timeout after {timeout}s",
            )
        except OSError as exc:
            return ProcessResult(command=command, returncode=126, stderr=str(exc))


class MockAdapter(Adapter):
    """Deterministic offline adapter used for demos and tests; never a real result."""

    def __init__(self, spec: AgentSpec, label: str = ""):
        super().__init__(spec)
        self.label = label

    def available(self) -> bool:
        return True

    def _rule_text(self, prompt: str, model: str, tools=None, workspace_write=None) -> str:
        text = prompt.strip().lower()
        if text.startswith("analyze this request"):
            return (
                f"# Mock plan.md (model={model})\n\n"
                "- Goal: provide a runnable demo artifact for the requested workflow.\n"
                "- Assumptions: mock adapters; no real agent calls.\n"
                "- Open questions: replace mock rules with real adapter output later.\n"
            )
        if text.startswith("using the plan below"):
            return (
                f"# Mock design.md (model={model})\n\n"
                "## Modules\n- planner / architect / coder / reviewer / tester / reporter\n"
                "## Interfaces\n- stage input -> text artifact -> downstream context\n"
                "## Test strategy\n- deterministic mock checks plus pytest\n"
            )
        if text.startswith("implement the design"):
            return (
                f"# Mock implementation.diff (model={model})\n\n"
                "--- mock diff ---\n"
                "+ demo endpoint GET /health\n"
                "+ demo CRUD /items in memory\n"
            )
        if text.startswith("review the implementation"):
            return (
                f"# Mock review.md (model={model})\n\n"
                "Blocking issues: none (mock).\n"
                "Minor: mock output is not real code; replace rules for production.\n"
            )
        if text.startswith("run the test suite"):
            return (
                f"# Mock test-report.md (model={model})\n\n"
                "Command: mock-pytest\n"
                "PASS 3 / FAIL 0\n"
            )
        if text.startswith("produce a delivery report"):
            return (
                f"# Mock report.md (model={model})\n\n"
                "Scope: default-pipeline demo.\n"
                "Evidence: mock artifacts written by the hub.\n"
                "Residual risks: mock outputs are not real execution evidence.\n"
            )
        return (
            f"[mock:{self.name}] model={model} tools={','.join(tools or []) or '-'} write={workspace_write}\n"
            f"echo: {prompt[:300]}"
        )

    def run(self, prompt, model, tools=None, workdir=None, timeout=120, workspace_write=None) -> ProcessResult:
        text = self._rule_text(prompt, model, tools, workspace_write)
        return ProcessResult(
            command=[f"mock:{self.name}"],
            returncode=0,
            stdout=text,
        )


def make_adapters(agents: dict, mock: bool = False) -> dict:
    adapters = {}
    for name, spec in agents.items():
        adapters[name] = MockAdapter(spec) if mock else Adapter(spec)
    return adapters
