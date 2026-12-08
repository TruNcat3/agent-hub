"""AgentHub command-line entry point (also serves the TUI and GUI)."""
from __future__ import annotations

import argparse
import json
import sys

from agenthub.config import HubConfig, ConfigError
from agenthub.adapters import make_adapters
from agenthub.workflow import WorkflowEngine


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub", description="Multi-platform agent orchestration hub")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("agents", help="list configured agents and models")
    sub.add_parser("workflows", help="list configured workflows")

    run = sub.add_parser("run", help="run a workflow")
    run.add_argument("--workflow", default="default-pipeline")
    run.add_argument("--input", required=True)
    run.add_argument("--workdir", default=".")
    run.add_argument("--mock", action="store_true", help="use offline mock adapters (no real agent calls)")
    run.add_argument("--json", action="store_true")

    tui = sub.add_parser("tui", help="open the terminal UI")
    tui.add_argument("--workflow", default="default-pipeline")
    tui.add_argument("--mock", action="store_true", help="use offline mock adapters")

    gui = sub.add_parser("gui", help="open the desktop UI")
    gui.add_argument("--workflow", default="default-pipeline")
    gui.add_argument("--mock", action="store_true", help="use offline mock adapters")

    return parser


def cmd_agents(config: HubConfig) -> None:
    for name, spec in config.agents.items():
        print(f"{name}: binary={spec.binary} models={spec.models}")


def cmd_workflows(config: HubConfig) -> None:
    for name, wf in config.workflows.items():
        print(f"{name}: {wf.description}")
        for s in wf.stages:
            print(f"  {s.id:10} {s.module:12} {s.agent:8} {s.model}")


def cmd_run(config: HubConfig, args) -> None:
    adapters = make_adapters(config.agents, mock=args.mock)
    engine = WorkflowEngine(config, adapters)
    workflow = config.workflow(args.workflow)
    results = engine.run(workflow, args.input, workdir=args.workdir)
    if args.json:
        print(json.dumps({k: r.__dict__ for k, r in results.items()}, ensure_ascii=False, indent=2))
    else:
        for r in results.values():
            print(f"{r.stage_id:10} {r.status:8} {r.agent:8} {r.model:24} {r.duration_s:5.2f}s")
    if any(r.status == "failed" for r in results.values()):
        sys.exit(1)


def main(argv=None) -> None:
    argv = argv if argv is not None else sys.argv[1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = HubConfig()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.command == "agents":
        cmd_agents(config)
    elif args.command == "workflows":
        cmd_workflows(config)
    elif args.command == "run":
        cmd_run(config, args)
    elif args.command == "tui":
        from agenthub.ui.tui import run_tui
        run_tui(config, args.workflow, mock=args.mock)
    elif args.command == "gui":
        from agenthub.ui.gui import run_gui
        run_gui(config, args.workflow, mock=args.mock)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
