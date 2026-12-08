from pathlib import Path

import pytest

from agenthub.config import HubConfig, ConfigError
from agenthub.adapters import Adapter, MockAdapter, make_adapters
from agenthub.workflow import WorkflowEngine


@pytest.fixture
def config():
    return HubConfig(Path(__file__).resolve().parent.parent)


def test_config_loads(config):
    assert set(config.agents) == {"hermes", "opencode", "codex", "claude"}
    assert "default-pipeline" in config.workflows
    assert len(config.workflow("default-pipeline").stages) == 6


def test_unknown_model_is_allowed_but_unknown_agent_is_not(config):
    with pytest.raises(ConfigError):
        config.agent("nope")


def test_adapter_command_substitutes(config):
    adapter = Adapter(config.agents["hermes"])
    cmd = adapter.build_command("hello", "deepseek-v4.1-flash", ["read_file", "terminal"], ".")
    assert "hermes" in cmd[0].lower()
    assert "hello" in cmd and "deepseek-v4.1-flash" in cmd


def test_mock_workflow_runs_all_stages(config):
    adapters = make_adapters(config.agents, mock=True)
    engine = WorkflowEngine(config, adapters)
    results = engine.run(config.workflow("default-pipeline"), "demo request", workdir=".")
    assert all(r.status == "done" for r in results.values())
    assert set(results) == {"intake", "design", "implement", "review", "verify", "report"}


def test_failure_blocks_dependents(config):
    adapters = make_adapters(config.agents, mock=True)

    def broken(stage, prompt):
        return None

    # force one stage to fail by swapping adapter
    class FailAdapter(MockAdapter):
        def run(self, prompt, model, tools=None, workdir=None, timeout=120, workspace_write=None):
            from agenthub.adapters import ProcessResult
            return ProcessResult(returncode=1, stdout="", stderr="boom")

    adapters["codex"] = FailAdapter(config.agents["codex"])
    engine = WorkflowEngine(config, adapters)
    results = engine.run(config.workflow("default-pipeline"), "demo", workdir=".")
    assert results["review"].status == "failed"
    assert results["verify"].status == "skipped"
    assert results["report"].status == "skipped"


def test_model_override(config):
    adapters = make_adapters(config.agents, mock=True)
    engine = WorkflowEngine(config, adapters)
    results = engine.run(
        config.workflow("default-pipeline"),
        "demo",
        model_overrides={"intake": "anthropic/claude-sonnet-4.5"},
    )
    assert results["intake"].model == "anthropic/claude-sonnet-4.5"


def test_ask_returns_output(config):
    adapters = make_adapters(config.agents, mock=True)
    engine = WorkflowEngine(config, adapters)
    engine.run(config.workflow("default-pipeline"), "demo")
    result = engine.ask("intake", "Why did you choose that?")
    assert result.status == "done"
    assert result.output_text.startswith("[mock:hermes]")
