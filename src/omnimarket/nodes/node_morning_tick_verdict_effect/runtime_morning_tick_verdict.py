# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_morning_tick_verdict_effect``: the tick's verdict.

Two uses, both called by the tick driver (OMN-20689):

* ``--check-workflow NAME``: exit 0 when the reader table names NAME, else 78.
* ``--workflow NAME --phase P --exit N --run-log F ...``: read the declared reader's
  evidence, judge the fire and print one JSON line (the result model) on stdout.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from omnimarket.models.morning_tick.model_tick_verdict import (
    ModelTickVerdictRunRequest,
    ModelVerdictPolicy,
)
from omnimarket.nodes.node_morning_tick_verdict_effect.handlers.handler_morning_tick_verdict_run import (
    HandlerMorningTickVerdictRun,
)

TABLE = Path(__file__).with_name("verdict_readers.yaml")


def load_policy(path: Path = TABLE) -> ModelVerdictPolicy:
    return ModelVerdictPolicy.model_validate(yaml.safe_load(path.read_text("utf-8")))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="morning_tick_verdict")
    ap.add_argument("--check-workflow")
    ap.add_argument("--workflow")
    ap.add_argument("--phase", default="completed")
    ap.add_argument("--exit", type=int, default=0, dest="exit_code")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--run-log", type=Path)
    ap.add_argument("--run-date", default="")
    ap.add_argument("--fire-id", default="")
    ap.add_argument("--result-file", type=Path)
    ap.add_argument("--tick-result-file", type=Path)
    args = ap.parse_args(argv)
    policy = load_policy()
    if args.check_workflow:
        if args.check_workflow in policy.readers:
            return 0
        sys.stderr.write(
            f"morning_tick_verdict: {args.check_workflow} has no verdict reader in the reader table\n"
        )
        return policy.refused_exit
    if not args.workflow or args.run_log is None:
        ap.error("--workflow and --run-log are required")
    request = ModelTickVerdictRunRequest(
        workflow=args.workflow,
        phase=args.phase,
        exit=args.exit_code,
        selftest=args.selftest,
        run_log=str(args.run_log),
        run_date=args.run_date,
        fire_id=args.fire_id,
        result_file=str(args.result_file) if args.result_file else None,
        tick_result_file=str(args.tick_result_file) if args.tick_result_file else None,
    )
    result = HandlerMorningTickVerdictRun(policy).handle(request)
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
