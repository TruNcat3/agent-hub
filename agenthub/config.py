"""Configuration loading for AgentHub."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import yaml


@dataclass
class AgentSpec:
    name: str
    binary: str
    command: List[str]
    models: List[str] = field(default_factory=list)
    tools_flag: List[str] = field(default_factory=list)
    parser: str = "text"
    binary_path: Optional[str] = None
    auth_check: List[str] = field(default_factory=list)
    toolset_map: Dict[str, str] = field(default_factory=dict)
    write_flag: List[str] = field(default_factory=list)


@dataclass
class PermissionProfile:
    name: str
    allowed_tools: List[str] = field(default_factory=list)
    workspace_write: bool = False
    network: bool = False
    approval: str = "auto"


@dataclass
class Stage:
    id: str
    module: str
    agent: str
    model: str
    permissions: str
    prompt: str
    output: Optional[str] = None
    depends_on: List[str] = field(default_factory=list)
    parallel_group: Optional[str] = None


@dataclass
class Workflow:
    name: str
    description: str
    stages: List[Stage]


class ConfigError(ValueError):
    pass


def _load_yaml(path: Path) -> dict:
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ConfigError(f"config file is not a mapping: {path}")
    return data


class HubConfig:
    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else Path(__file__).resolve().parent.parent
        self.config_dir = self.root / "config"
        self.agents: Dict[str, AgentSpec] = {}
        self.permissions: Dict[str, PermissionProfile] = {}
        self.workflows: Dict[str, Workflow] = {}
        self.load()

    def load(self) -> None:
        agents_data = _load_yaml(self.config_dir / "agents.yaml")
        for name, raw in agents_data.get("agents", {}).items():
            self.agents[name] = AgentSpec(
                name=name,
                binary=raw.get("binary", name),
                command=list(raw.get("command", [])),
                models=list(raw.get("models", [])),
                tools_flag=list(raw.get("tools_flag", [])),
                parser=raw.get("parser", "text"),
                binary_path=raw.get("binary_path"),
                auth_check=list(raw.get("auth_check", [])),
                toolset_map=dict(raw.get("toolset_map", {})),
                write_flag=list(raw.get("write_flag", [])),
            )

        perm_data = _load_yaml(self.config_dir / "permissions.yaml")
        for name, raw in perm_data.get("profiles", {}).items():
            self.permissions[name] = PermissionProfile(
                name=name,
                allowed_tools=list(raw.get("allowed_tools", [])),
                workspace_write=bool(raw.get("workspace_write", False)),
                network=bool(raw.get("network", True)),
                approval=raw.get("approval", "auto"),
            )

        workflow_dir = self.config_dir / "workflows"
        if not workflow_dir.is_dir():
            raise ConfigError(f"missing workflow directory: {workflow_dir}")
        for path in sorted(workflow_dir.glob("*.yaml")) + sorted(workflow_dir.glob("*.yml")):
            raw = _load_yaml(path)
            stages = [
                Stage(
                    id=s["id"],
                    module=s["module"],
                    agent=s["agent"],
                    model=s["model"],
                    permissions=s.get("permissions", "read-only"),
                    prompt=s.get("prompt", ""),
                    output=s.get("output"),
                    depends_on=list(s.get("depends_on", [])),
                    parallel_group=s.get("parallel_group"),
                )
                for s in raw.get("stages", [])
            ]
            wf = Workflow(
                name=raw.get("name", path.stem),
                description=raw.get("description", ""),
                stages=stages,
            )
            self.workflows[wf.name] = wf
            self.validate_workflow(wf)

    def validate_workflow(self, workflow: Workflow) -> None:
        ids = [s.id for s in workflow.stages]
        if len(ids) != len(set(ids)):
            raise ConfigError(f"workflow {workflow.name}: duplicate stage ids")
        seen = set()
        for stage in workflow.stages:
            if stage.agent not in self.agents:
                raise ConfigError(f"workflow {workflow.name}: unknown agent {stage.agent!r}")
            if stage.permissions not in self.permissions:
                raise ConfigError(
                    f"workflow {workflow.name}: unknown permission profile {stage.permissions!r}"
                )
            for dep in stage.depends_on:
                if dep not in ids:
                    raise ConfigError(
                        f"workflow {workflow.name}: stage {stage.id} depends on unknown {dep!r}"
                    )
                if dep in seen:
                    continue
            seen.add(stage.id)
        # detect cycles
        graph = {s.id: set(s.depends_on) for s in workflow.stages}
        visiting, visited = set(), set()

        def dfs(node: str) -> None:
            if node in visited:
                return
            if node in visiting:
                raise ConfigError(f"workflow {workflow.name}: dependency cycle at {node}")
            visiting.add(node)
            for dep in graph[node]:
                dfs(dep)
            visiting.remove(node)
            visited.add(node)

        for node in graph:
            dfs(node)

    def workflow(self, name: str) -> Workflow:
        if name not in self.workflows:
            raise ConfigError(f"unknown workflow {name!r}; available: {sorted(self.workflows)}")
        return self.workflows[name]

    def agent(self, name: str) -> AgentSpec:
        if name not in self.agents:
            raise ConfigError(f"unknown agent {name!r}; available: {sorted(self.agents)}")
        return self.agents[name]
