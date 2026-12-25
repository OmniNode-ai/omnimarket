# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly refresh's command: rewrite the tracker's owner and action cells from the newest tick.

``run --tracker <active-work.md> --ticks <ticks.jsonl> --open-prs <file>``. Sends one verdict
command per row with an open pull request and replaces the tracker file only when a row was written.
Exit 0 when every such row was written (or there was none), 1 when any row was left as it was,
3 INDETERMINATE when an input or the bus could not be used.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.handlers.bus_binding.node_broker import NodeBrokerResolutionError
from omnimarket.nodes.node_active_work_owner_refresh_effect.adapter_bus_verdict_dispatch import (
    AdapterBusVerdictDispatch,
)
from omnimarket.nodes.node_active_work_owner_refresh_effect.handlers.handler_active_work_owner_refresh import (
    HandlerActiveWorkOwnerRefresh,
)
from omnimarket.nodes.node_active_work_owner_refresh_effect.models.model_active_work_owner_refresh import (
    ModelActiveWorkOwnerRefreshRequest,
)


def main(argv: list[str], handler: HandlerActiveWorkOwnerRefresh) -> int:
    parser = argparse.ArgumentParser(prog="node_active_work_owner_refresh_effect")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--tracker", type=Path, required=True)
    run.add_argument("--ticks", type=Path, required=True)
    run.add_argument(
        "--open-prs", type=Path, required=True, help="repo#number, one per line"
    )
    run.add_argument(
        "--controller-tick-at",
        help="ISO-Z time of the controller host's newest tick, when --ticks is a copy",
    )
    args = parser.parse_args(argv)
    try:
        ticks = [t for t in args.ticks.read_text(encoding="utf-8").splitlines() if t]
        if not ticks:
            raise ValueError(f"{args.ticks.name} holds no tick")
        request = ModelActiveWorkOwnerRefreshRequest(
            tracker_text=args.tracker.read_text(encoding="utf-8"),
            tick_line=ticks[-1],
            now=datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            open_prs=frozenset(args.open_prs.read_text(encoding="utf-8").split()),
            controller_tick_at=args.controller_tick_at,
        )
        result = handler.handle(request)
        if result.written_rows:
            staged = args.tracker.with_name(f"{args.tracker.name}.refresh")
            staged.write_text(result.tracker_text, encoding="utf-8")
            os.replace(staged, args.tracker)
    except (ValueError, OSError, NodeBrokerResolutionError, ModelOnexError) as exc:
        sys.stderr.write(f"INDETERMINATE: {exc}\n")
        return 3
    sys.stdout.write(result.model_dump_json(exclude={"tracker_text"}) + "\n")
    return 1 if result.refusals else 0


if __name__ == "__main__":
    sys.exit(
        main(
            sys.argv[1:],
            HandlerActiveWorkOwnerRefresh(dispatch=AdapterBusVerdictDispatch()),
        )
    )
