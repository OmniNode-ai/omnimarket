# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the pinned tree pass, the unit the host installer renders (OMN-22171).

The unit passes ``--omni-home`` and ``--state-dir``. The tick runs the host reconcile node's handler
with scope ``pinned_trees``: a unit whose branch install has merged or expired is re-rendered onto the
canonical clone, and each unit still on another tree gets a drift line. ``last-run.json`` in the state
directory holds the tick's receipt. Exit 0: the pass ran, or a live reconcile holds the host lock and
the next tick runs it. Exit 3: the pass could not be run.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.model_host_reconcile import ModelHostReconcileCommand
from omnimarket.nodes.node_host_reconcile_compute.handlers.handler_host_reconcile_compute import (
    HandlerHostReconcileCompute,
)

from .handlers.adapter_publisher import ContractEventPublisher, publish_topics
from .handlers.handler_host_reconcile_effect import HandlerHostReconcileEffect


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="node_host_reconcile_effect.tick", description=__doc__
    )
    parser.add_argument("--omni-home", dest="workspace_root", required=True)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--branch", default="dev")
    parser.add_argument(
        "--check", action="store_true", help="report each tree, change nothing"
    )
    parser.add_argument(
        "--probe", action="store_true", help="start check: parse and exit"
    )
    args = parser.parse_args(argv)
    if args.probe:
        return 0
    handler = HandlerHostReconcileEffect(
        evaluator=HandlerHostReconcileCompute(),
        publisher=ContractEventPublisher(),
        completed_topic=publish_topics()[1],
        slack_topic=publish_topics()[0],
    )
    result = handler.handle(
        ModelHostReconcileCommand(
            workspace_root=args.workspace_root,
            branch=args.branch,
            mode="check" if args.check else "repair",
            scope="pinned_trees",
            target_host=socket.gethostname(),
        )
    )
    for diagnostic in result.diagnostics:
        sys.stderr.write(f"[pinned-tree-reconcile] {diagnostic}\n")
    code = 0 if result.exit_code == 4 else result.exit_code
    args.state_dir.mkdir(parents=True, exist_ok=True)
    held = args.state_dir / "last-run.json.tmp"
    held.write_text(
        json.dumps(
            {
                "ran_at": datetime.now(UTC).isoformat(),
                "exit_code": code,
                "pinned_trees": [
                    row.model_dump(mode="json") for row in result.pinned_trees
                ],
                "diagnostics": list(result.diagnostics),
            }
        ),
        encoding="utf-8",
    )
    held.replace(args.state_dir / "last-run.json")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
