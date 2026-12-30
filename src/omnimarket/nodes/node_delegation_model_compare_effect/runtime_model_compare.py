# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_delegation_model_compare_effect run --backend-id ID [--backend-id ID ...]`` (OMN-27910).

Runs the delegation quality set once against each named backend (``--backend-id``, or ``--backend-ids-file``), every run pinned to it, and prints the per-backend table.
Exits 0 when every run came back with a receipt (a run the quality gate rejected is a result, not a failure), 1 when any run
printed no receipt, 2 for a request that cannot be run (no backend, an unknown task, a lane other than dev).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from omnimarket.handlers.second_arm_scheduled_tick import run_command
from omnimarket.nodes.node_delegation_model_compare_effect.handlers.runner_model_compare import (
    CommandRunner,
    ModelCompareRunner,
    load_quality_set,
)
from omnimarket.nodes.node_delegation_model_compare_effect.models import (
    ModelModelCompareRequest,
)

PROG = "node_delegation_model_compare_effect"


def backend_ids_from_file(path: str) -> list[str]:
    """The backend ids a list file names: one per line, blank lines and ``#`` comments skipped."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def main(
    argv: Sequence[str] | None = None, *, runner: CommandRunner = run_command
) -> int:
    parser = argparse.ArgumentParser(prog=PROG)
    verbs = parser.add_subparsers(dest="verb", required=True)
    run = verbs.add_parser(
        "run", help="run the quality set once against each named backend"
    )
    run.add_argument(
        "--backend-id",
        action="append",
        dest="backend_ids",
        default=[],
        help="a routing backend id (repeatable)",
    )
    run.add_argument(
        "--backend-ids-file",
        help="a file naming backend ids, one per line, added to any --backend-id (a backend id names its host, so a deployment files the list)",
    )
    run.add_argument(
        "--task-id",
        action="append",
        dest="task_ids",
        default=[],
        help="a quality-set task id (repeatable); default all",
    )
    run.add_argument(
        "--timeout-seconds", type=int, help="the bound of one delegate command"
    )
    run.add_argument(
        "--json", action="store_true", help="print the typed result as one JSON line"
    )
    args = parser.parse_args(argv)
    try:
        backend_ids = [
            *args.backend_ids,
            *(
                backend_ids_from_file(args.backend_ids_file)
                if args.backend_ids_file
                else []
            ),
        ]
        fields: dict[str, object] = {
            "backend_ids": tuple(backend_ids),
            "task_ids": tuple(args.task_ids),
        }
        if args.timeout_seconds is not None:
            fields["timeout_seconds"] = args.timeout_seconds
        request = ModelModelCompareRequest(**fields)
        result = ModelCompareRunner(runner).run(request, load_quality_set())
    except (OSError, ValidationError, ValueError) as exc:
        sys.stderr.write(f"{PROG}: {exc}\n")
        return 2
    sys.stdout.write((result.model_dump_json() if args.json else result.table) + "\n")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
