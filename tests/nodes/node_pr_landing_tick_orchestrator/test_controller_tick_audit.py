# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The audit joins the controller's ticks.jsonl to the compared ticks and names what is missing (OMN-23757).

The compared ticks are written by the orchestrator's own compare, and the failing control removes
one of them from the middle of the ledger.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.landing_controller_tick import (
    EnumControllerTickAuditVerdict,
    ModelComparedTick,
    ModelControllerTickAuditResult,
    ModelControllerTickAuditSpec,
    ModelControllerTickLedgerRequest,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_controller_tick_ledger import (
    HandlerControllerTickLedger,
)

pytestmark = pytest.mark.unit

ZERO = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
NOW = ZERO + timedelta(minutes=10)


def _row(tick: int, minute: int) -> str:
    at = ZERO + timedelta(minutes=minute)
    return json.dumps({"tick": tick, "ts": at.strftime("%Y-%m-%dT%H:%M:%SZ")})


def _audit(
    tmp_path: Path,
    compared: tuple[int, ...],
    rows: tuple[str, ...] = (_row(1, 1), _row(2, 2), _row(3, 3)),
    *,
    grace_seconds: int = 0,
    tail_bytes: int = 65536,
    now: datetime = NOW,
) -> ModelControllerTickAuditResult:
    ticks = tmp_path / "ticks.jsonl"
    ticks.write_text("".join(row + "\n" for row in rows), encoding="utf-8")
    ledger = HandlerControllerTickLedger()
    journal = str(tmp_path / "compared.jsonl")
    for tick in compared:
        ledger.handle(
            ModelControllerTickLedgerRequest(
                journal_path=journal,
                record=ModelComparedTick(
                    controller_tick=tick, observed_at=ZERO + timedelta(minutes=tick)
                ),
            )
        )
    result = ledger.handle(
        ModelControllerTickLedgerRequest(
            journal_path=journal,
            audit=ModelControllerTickAuditSpec(
                controller_ticks_path=str(ticks),
                tail_bytes=tail_bytes,
                grace_seconds=grace_seconds,
                now=now,
            ),
        )
    )
    assert result.audit is not None
    return result.audit


def test_every_tick_compared_is_green(tmp_path: Path) -> None:
    result = _audit(tmp_path, (1, 2, 3))

    assert result.verdict is EnumControllerTickAuditVerdict.GREEN
    assert (result.audited, result.uncompared, result.pending) == (3, (), ())


def test_a_tick_removed_from_the_compared_turns_the_audit_red(tmp_path: Path) -> None:
    result = _audit(tmp_path, (1, 3))

    assert result.verdict is EnumControllerTickAuditVerdict.RED
    assert result.uncompared == (2,)


def test_a_tick_younger_than_the_grace_is_pending(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        (1, 2),
        grace_seconds=120,
        now=ZERO + timedelta(minutes=3, seconds=30),
    )

    assert result.verdict is EnumControllerTickAuditVerdict.GREEN
    assert result.pending == (3,)


def test_ticks_before_the_oldest_compared_are_outside_the_audit(tmp_path: Path) -> None:
    result = _audit(tmp_path, (2, 3))

    assert result.verdict is EnumControllerTickAuditVerdict.GREEN
    assert result.audited == 2


def test_receipts_with_no_tick_and_malformed_lines_are_not_ticks(
    tmp_path: Path,
) -> None:
    rows = (
        _row(1, 1),
        json.dumps({"status": "DEFERRED", "ts": "2026-01-01T12:02:00Z"}),
        "not json",
        json.dumps([1]),
        json.dumps({"tick": True, "ts": "2026-01-01T12:02:00Z"}),
        json.dumps({"tick": 9}),
    )

    result = _audit(tmp_path, (1,), rows)

    assert result.verdict is EnumControllerTickAuditVerdict.GREEN
    assert result.audited == 1


def test_a_tail_that_starts_inside_a_line_drops_that_line(tmp_path: Path) -> None:
    last = _row(3, 3)

    result = _audit(tmp_path, (1, 3), tail_bytes=len(last) + 5)

    assert result.audited == 1
    assert result.verdict is EnumControllerTickAuditVerdict.GREEN


def test_nothing_compared_yet_is_unread_never_green(tmp_path: Path) -> None:
    result = _audit(tmp_path, ())

    assert result.verdict is EnumControllerTickAuditVerdict.UNREAD


def test_a_missing_tick_log_is_unread_never_green(tmp_path: Path) -> None:
    ledger = HandlerControllerTickLedger()
    ledger.handle(
        ModelControllerTickLedgerRequest(
            record=ModelComparedTick(controller_tick=1, observed_at=ZERO)
        )
    )

    result = ledger.handle(
        ModelControllerTickLedgerRequest(
            audit=ModelControllerTickAuditSpec(
                controller_ticks_path=str(tmp_path / "absent.jsonl"),
                tail_bytes=65536,
                grace_seconds=0,
                now=NOW,
            )
        )
    )

    assert result.audit is not None
    assert result.audit.verdict is EnumControllerTickAuditVerdict.UNREAD
