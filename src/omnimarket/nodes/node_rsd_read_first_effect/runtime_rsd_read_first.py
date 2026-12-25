# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command line of node_rsd_read_first_effect. Both verdicts exit 0; the first line says which."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from omnimarket.nodes.node_rsd_read_first_effect.handlers.handler_rsd_read_first import (
    HandlerRsdReadFirst,
)
from omnimarket.nodes.node_rsd_read_first_effect.models import (
    EnumReadFirstVerdict,
    ModelReadFirstRequest,
    ModelReadFirstResult,
)


def render(result: ModelReadFirstResult) -> str:
    """The verdict line, then each command with its exit code and indented output tail."""
    if result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED:
        lines = [
            f"RSD-READ-FIRST NOTHING-CHANGED ticket={result.ticket} head={result.head}"
        ]
    else:
        lines = [f"RSD-READ-FIRST PROCEED reason={result.reason}"]
    for reading in result.readings:
        lines.append(
            f"criterion={reading.label} exit={reading.exit_code} command={reading.command}"
        )
        lines.extend(f"  | {line}" for line in reading.output_tail.splitlines())
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m omnimarket.nodes.node_rsd_read_first_effect"
    )
    parser.add_argument("--ticket", required=True)
    parser.add_argument("--labels", required=True, help="comma separated, AC1,AC2")
    parser.add_argument("--criteria-file", required=True)
    parser.add_argument("--worktree", required=True)
    args = parser.parse_args(argv)
    labels = tuple(part.strip() for part in args.labels.split(",") if part.strip())
    if not labels:
        parser.error("--labels names no criterion")
    handler = HandlerRsdReadFirst()
    result = handler.handle(
        ModelReadFirstRequest(
            ticket=args.ticket,
            labels=labels,
            criteria_file=args.criteria_file,
            worktree=args.worktree,
        )
    )
    sys.stdout.write(render(result))
    return 0
