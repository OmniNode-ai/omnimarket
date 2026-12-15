# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lane_result_sweep_effect <verb> --since <stamp>``.

``sweep``  classify the receipts since the stamp and append the class, action and reading rows.
``probe``  the same judgement, appending nothing.
``close``  write one TERMINAL for each finished lane (receipt status done or failed, exit code set) that
           has an open CLAIM and no TERMINAL; ``close --dry`` only counts them (OMN-27494).

Each verb prints the result as one JSON object. Exit codes: 0 the run completed (a NOT WORKING
reading is still 0: a reading refuses nothing); 1 the run failed (an append that did not land);
3 a deployment fact is missing (no overlay, no host name, no ledger route).
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.model_lane_result_sweep import ModelLaneResultSweepCommand
from omnimarket.models.model_lane_terminal_close import ModelLaneTerminalCloseCommand
from omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_result_sweep import (
    HandlerLaneResultSweep,
)
from omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_terminal_close import (
    HandlerLaneTerminalClose,
)
from omnimarket.nodes.node_lane_result_sweep_effect.overlay import load_overlay
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_appender,
    build_row_source,
)


def _run(arguments: argparse.Namespace, write: bool) -> int:
    overlay = load_overlay()
    since = datetime.fromisoformat(arguments.since.replace("Z", "+00:00")).astimezone(
        UTC
    )
    handler = HandlerLaneResultSweep(
        overlay=overlay,
        ledger=build_row_source(overlay.ledger_read),
        appender=build_appender(overlay.ledger_append, overlay.publish.lane)
        if write
        else None,
        clock=lambda: datetime.now(UTC),
    )
    result = handler.handle(
        ModelLaneResultSweepCommand(
            correlation_id=arguments.correlation_id or str(uuid.uuid4()),
            since=since,
            write=write,
        )
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.status == "completed" else 1


def _close(arguments: argparse.Namespace) -> int:
    overlay = load_overlay()
    since = datetime.fromisoformat(arguments.since.replace("Z", "+00:00")).astimezone(
        UTC
    )
    write = not arguments.dry
    handler = HandlerLaneTerminalClose(
        overlay=overlay,
        ledger=build_row_source(overlay.ledger_read),
        appender=build_appender(overlay.ledger_append, overlay.publish.lane)
        if write
        else None,
        clock=lambda: datetime.now(UTC),
    )
    result = handler.handle(
        ModelLaneTerminalCloseCommand(
            correlation_id=arguments.correlation_id or str(uuid.uuid4()),
            since=since,
            receipts_dir=Path(arguments.receipts_dir),
            write=write,
        )
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.status == "completed" else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_lane_result_sweep_effect")
    parser.add_argument("verb", choices=("sweep", "probe", "close"))
    parser.add_argument("--since", required=True)
    parser.add_argument("--correlation-id")
    parser.add_argument("--receipts-dir", help="the close verb's receipts directory")
    parser.add_argument("--dry", action="store_true")
    arguments = parser.parse_args(argv)
    try:
        if arguments.verb == "close":
            if not arguments.receipts_dir:
                parser.error("close needs --receipts-dir")
            return _close(arguments)
        return _run(arguments, write=arguments.verb == "sweep")
    except (NodeOverlayError, LedgerRouteError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE {type(exc).__name__}: {exc}\n")
        return 3


__all__ = ["main"]
