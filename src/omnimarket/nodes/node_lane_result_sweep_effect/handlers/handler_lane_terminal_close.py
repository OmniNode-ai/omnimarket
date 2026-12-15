# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Close open CLAIMs for finished lanes whose own TERMINAL the ledger refused (OMN-27494).

Reads every receipt under ``receipts_dir``, identifies finished lanes with an open CLAIM and no
TERMINAL, and writes one TERMINAL row per lane that closes the CLAIM with a reason from the closed
list.  Idempotent: a second pass finds the TERMINAL already written and closes nothing more.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.models.model_lane_terminal_close import (
    ModelLaneTerminalCloseCommand,
    ModelLaneTerminalCloseResult,
)
from omnimarket.nodes.node_lane_result_sweep_effect.overlay import (
    ModelLaneResultSweepOverlay,
)
from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
    stamp_text,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

_ROW_TYPE = "TERMINAL"
_CLOSED_OUTCOMES = frozenset(
    {"blocked", "partial", "handed-off", "done", "skipped-owned", "unknown"}
)
_FINISHED_STATUSES = frozenset({"done", "failed"})


def _parse_stamp(text: str) -> datetime | None:
    """Parse a stamp string like ``2026-11-07T15:00:00Z`` into a UTC datetime."""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except (ValueError, AttributeError):
        return None


def _load_receipts(receipts_dir: Path) -> list[dict[str, Any]]:
    """Read every ``*/*.json`` receipt, skipping ``*.finished.json``."""
    receipts: list[dict[str, Any]] = []
    if not receipts_dir.is_dir():
        return receipts
    for lane_dir in sorted(receipts_dir.iterdir()):
        if not lane_dir.is_dir():
            continue
        for json_file in sorted(lane_dir.glob("*.json")):
            if json_file.name.endswith(".finished.json"):
                continue
            try:
                data = json.loads(json_file.read_text())
                if isinstance(data, dict):
                    receipts.append(data)
            except (json.JSONDecodeError, OSError):
                continue
    return receipts


def _is_finished(receipt: dict[str, Any]) -> bool:
    """A receipt is finished when status is done/failed, exit_code is int, ledger.claim is a
    stamp, and ledger.terminal is falsy."""
    status = receipt.get("status")
    if status not in _FINISHED_STATUSES:
        return False
    if not isinstance(receipt.get("exit_code"), int):
        return False
    ledger = receipt.get("ledger")
    if not isinstance(ledger, dict):
        return False
    claim_stamp = ledger.get("claim")
    if not claim_stamp or _parse_stamp(str(claim_stamp)) is None:
        return False
    if ledger.get("terminal"):
        return False
    return True


def _outcome_of(receipt: dict[str, Any]) -> str:
    """Map receipt to a closed-list outcome string."""
    outcome = receipt.get("outcome")
    if isinstance(outcome, str) and outcome in _CLOSED_OUTCOMES:
        return outcome
    if receipt.get("status") == "failed":
        return "failed"
    return "unknown"


def _reason_suffix(outcome: str) -> str:
    """The delegation_reason suffix: the outcome when it is in the closed set, else unknown."""
    return outcome if outcome in _CLOSED_OUTCOMES else "unknown"


class HandlerLaneTerminalClose:
    """``handle(ModelLaneTerminalCloseCommand) -> ModelLaneTerminalCloseResult``."""

    def __init__(
        self,
        *,
        overlay: ModelLaneResultSweepOverlay,
        ledger: ProtocolLedgerRowSource,
        appender: ProtocolReadingAppender | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._overlay = overlay
        self._ledger = ledger
        self._appender = appender
        self._clock = clock

    def handle(
        self, command: ModelLaneTerminalCloseCommand
    ) -> ModelLaneTerminalCloseResult:
        now = self._clock().astimezone(UTC)
        until = now + timedelta(seconds=1)

        # Read CLAIM and TERMINAL rows from the ledger.
        claim_read = self._ledger.read(
            ModelLedgerQuery(since=command.since, until=until, row_type="CLAIM")
        )
        terminal_read = self._ledger.read(
            ModelLedgerQuery(since=command.since, until=until, row_type=_ROW_TYPE)
        )

        if claim_read.error or terminal_read.error:
            error_msg = claim_read.error or terminal_read.error or "ledger-read-error"
            return ModelLaneTerminalCloseResult(status="failed", error=error_msg)

        # Index existing CLAIM rows by (lane, stamp).
        claim_index: set[tuple[str, str]] = set()
        for row in claim_read.rows:
            lane = row.cells.get("lane", "")
            if lane:
                claim_index.add((lane, stamp_text(row.stamp)))

        # A lane's TERMINAL stamped at or after its CLAIM closes it, whether or not it carries a
        # closes-CLAIM cell (the reconciler's close names the CLAIM in its text only).
        last_terminal: dict[str, datetime] = {}
        for row in terminal_read.rows:
            lane = row.cells.get("lane", "")
            if lane and row.stamp > last_terminal.get(lane, row.stamp - timedelta(1)):
                last_terminal[lane] = row.stamp
        closed_claims: set[tuple[str, str]] = set()

        # Load receipts and find closable lanes.
        receipts = _load_receipts(command.receipts_dir)
        would_close = 0
        closed = 0
        closes: list[str] = []

        for receipt in receipts:
            if not _is_finished(receipt):
                continue

            lane = receipt.get("lane", "")
            if not lane:
                continue

            ledger_data = receipt.get("ledger", {})
            claim_stamp_raw = str(ledger_data.get("claim", ""))
            claim_dt = _parse_stamp(claim_stamp_raw)
            if claim_dt is None:
                continue

            claim_stamp_str = stamp_text(claim_dt)

            # Skip when no CLAIM row exists for this lane+stamp.
            if (lane, claim_stamp_str) not in claim_index:
                continue

            # Skip when a TERMINAL already closes this claim.
            if (lane, claim_stamp_str) in closed_claims:
                continue
            if lane in last_terminal and last_terminal[lane] >= claim_dt:
                continue

            # This lane needs a TERMINAL close.
            would_close += 1
            outcome = _outcome_of(receipt)
            reason = _reason_suffix(outcome)
            ticket = receipt.get("ticket", "")
            parent = receipt.get("parent", "")
            host = receipt.get("host", "")
            run_id = receipt.get("run_id", "")

            # Build the TERMINAL row cells.
            cells = " | ".join(
                [
                    f"lane={lane}",
                    f"ticket={ticket}",
                    f"actor={self._overlay.publish.actor}",
                    "model=none",
                    "friction=none",
                    f"closes-CLAIM={claim_stamp_str}",
                    f"outcome={outcome}",
                    "closed-by=lane-result-sweep",
                    f"parent={parent}",
                    f"host={host}",
                    f"run={run_id}",
                    "delegated=0",
                    f"delegation_reason=not-attempted:{reason}",
                    f"lane {lane} finished {receipt.get('status', 'unknown')} with exit {receipt.get('exit_code', '?')}",
                ]
            )
            row_text = f"{stamp_text(now)} | {_ROW_TYPE} | {cells}"

            closes.append(f"{lane}|{claim_stamp_str}|{outcome}|{reason}")

            if command.write:
                if self._appender is None:
                    return ModelLaneTerminalCloseResult(
                        status="failed", error="no-appender-for-a-writing-run"
                    )
                request_id = str(
                    uuid.uuid5(
                        uuid.NAMESPACE_URL, f"terminal-close|{lane}|{claim_stamp_str}"
                    )
                )
                append_outcome = self._appender.append(row_text + "\n", request_id)
                if not append_outcome.ok:
                    return ModelLaneTerminalCloseResult(
                        status="failed",
                        would_close=would_close,
                        closed=closed,
                        closes=tuple(closes),
                        error=f"append-failed:{append_outcome.status}",
                    )
                closed += 1
            closed_claims.add((lane, claim_stamp_str))

        return ModelLaneTerminalCloseResult(
            status="completed",
            would_close=would_close,
            closed=closed,
            closes=tuple(closes),
        )


__all__ = ["HandlerLaneTerminalClose"]
