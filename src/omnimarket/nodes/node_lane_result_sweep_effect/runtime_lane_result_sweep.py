# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lane_result_sweep_effect <verb> --since <stamp>``.

``sweep``  classify the receipts since the stamp and append the class, action and reading rows.
``probe``  the same judgement, appending nothing; it names the finished lanes ``sweep`` would close
           (``would_close``): a receipt done or failed with an exit code, an open CLAIM, no TERMINAL.

Each verb prints the result as one JSON object. Exit codes: 0 the run completed (a NOT WORKING
reading is still 0: a reading refuses nothing); 1 the run failed (an append that did not land);
3 a deployment fact is missing (no overlay, no host name, no ledger route).
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.model_lane_result_sweep import ModelLaneResultSweepCommand
from omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_result_sweep import (
    HandlerLaneResultSweep,
)
from omnimarket.nodes.node_lane_result_sweep_effect.overlay import load_overlay
from omnimarket.nodes.node_lane_result_sweep_effect.receipts import (
    DirectoryLaneRunReceipts,
    NoLaneRunReceipts,
    ProtocolLaneRunReceipts,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_appender,
    build_row_source,
    process_environment,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)


def run_sweep(
    since: datetime,
    correlation_id: str | None,
    write: bool,
    environ: Mapping[str, str] | None = None,
    ledger: ProtocolLedgerRowSource | None = None,
    appender: ProtocolReadingAppender | None = None,
) -> int:
    """Run the sweep over ``since``, print the result as one JSON line and return the exit code.

    ``ledger`` and ``appender`` are the sweep's ports; absent, they are built from the overlay's routes.
    """
    overlay = load_overlay(environ)
    env = process_environment() if environ is None else environ
    receipts: ProtocolLaneRunReceipts = NoLaneRunReceipts()
    if overlay.run_receipts is not None:
        directory = env.get(overlay.run_receipts.directory_env, "")
        if not directory:
            raise ValueError(f"{overlay.run_receipts.directory_env} is not set")
        receipts = DirectoryLaneRunReceipts(Path(directory))
    if ledger is None:
        ledger = build_row_source(overlay.ledger_read, environ)
    if appender is None and write:
        appender = build_appender(overlay.ledger_append, overlay.publish.lane, environ)
    handler = HandlerLaneResultSweep(
        overlay=overlay,
        ledger=ledger,
        appender=appender if write else None,
        clock=lambda: datetime.now(UTC),
        run_receipts=receipts,
    )
    result = handler.handle(
        ModelLaneResultSweepCommand(
            correlation_id=correlation_id or str(uuid.uuid4()),
            since=since,
            write=write,
        )
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.status == "completed" else 1


def _run(arguments: argparse.Namespace, write: bool) -> int:
    since = datetime.fromisoformat(arguments.since.replace("Z", "+00:00")).astimezone(
        UTC
    )
    return run_sweep(since, arguments.correlation_id, write)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_lane_result_sweep_effect")
    parser.add_argument("verb", choices=("sweep", "probe"))
    parser.add_argument("--since", required=True)
    parser.add_argument("--correlation-id")
    arguments = parser.parse_args(argv)
    try:
        return _run(arguments, write=arguments.verb == "sweep")
    except (NodeOverlayError, LedgerRouteError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE {type(exc).__name__}: {exc}\n")
        return 3


__all__ = ["main", "run_sweep"]
