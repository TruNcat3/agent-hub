"""Run the default workflow offline with mock adapters and print a status table."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from agenthub.config import HubConfig
from agenthub.adapters import make_adapters
from agenthub.workflow import WorkflowEngine


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentHub offline workflow demo")
    parser.add_argument("--workflow", default="default-pipeline")
    parser.add_argument("--input", default="Build a small REST service with tests")
    parser.add_argument("--workdir", default=".")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    config = HubConfig()
    adapters = make_adapters(config.agents, mock=True)
    engine = WorkflowEngine(config, adapters, continue_on_error=False)

    workflow = config.workflow(args.workflow)
    results = engine.run(workflow, args.input, workdir=args.workdir)

    if args.json:
        print(json.dumps({k: r.__dict__ for k, r in results.items()}, ensure_ascii=False, indent=2))
        return

    print(f"workflow: {workflow.name}  ({len(results)} stages)")
    print(f"{'stage':10} {'module':12} {'agent':8} {'model':24} {'status':8} {'sec':6}")
    for r in results.values():
        print(f"{r.stage_id:10} {r.module:12} {r.agent:8} {r.model:24} {r.status:8} {r.duration_s:6.2f}")

    out = Path(args.workdir) / "demo-output.json"
    out.write_text(
        json.dumps({k: r.__dict__ for k, r in results.items()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nresults written to {out}")


if __name__ == "__main__":
    main()
