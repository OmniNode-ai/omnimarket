# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The expected answers of ``judge_sent_line`` and the rows that count as evidence of a send (OMN-28592)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
    start_evidence,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelSentLine,
    ModelStartEvidence,
)
from tests.nodes.node_lab_fill_temporal_effect import plan_step as lane_queue

pytestmark = pytest.mark.unit

S = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)


def _at(seconds: int | None) -> datetime | None:
    return None if seconds is None else S + timedelta(seconds=seconds)


@pytest.mark.parametrize(
    ("claim", "end", "failed", "passed", "expected"),
    [
        (None, None, None, False, "wait"),
        (None, None, None, True, "hold"),
        (60, None, None, False, "started"),
        (60, None, None, True, "started"),
        (None, 60, None, True, "started"),
        (None, None, 60, False, "failed"),
        (None, None, 60, True, "failed"),
        (60, None, 120, True, "failed"),
        (120, None, 60, True, "started"),
        (None, 60, 120, True, "failed"),
        (None, 120, 60, True, "started"),
        (60, None, 60, True, "started"),
        (None, 60, 60, True, "started"),
        (60, 60, 60, True, "started"),
        # Three events at three times: the newest decides, not the first one present in a fixed order.
        (120, 30, 60, True, "started"),
        (30, 120, 60, True, "started"),
        (30, 60, 120, True, "failed"),
        (0, None, None, True, "hold"),
        (None, 0, None, False, "wait"),
        (None, None, 0, True, "hold"),
        (-60, None, None, True, "hold"),
        (None, None, -60, False, "wait"),
        (-60, None, 60, True, "failed"),
    ],
)
def test_sent_line_verdict(
    claim: int | None,
    end: int | None,
    failed: int | None,
    passed: bool,
    expected: str,
) -> None:
    verdict = lane_queue.judge_sent_line(
        ModelSentLine(started_at=S, clock_passed=passed),
        ModelStartEvidence(claim_at=_at(claim), end_at=_at(end), failed_at=_at(failed)),
    )
    assert verdict.value == expected


def _row(kind: str, seconds: int, cells: str = "") -> dict[str, str]:
    stamp = (S + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"row_type": kind, "raw_row": f"{stamp} | {kind} | lane=q-a{cells}"}


@pytest.mark.parametrize(
    ("rows", "end"),
    [
        # The end of an older run: its claim is before the send.
        ([_row("CLAIM", -600, " | run=r1"), _row("TERMINAL", 60, " | run=r1")], None),
        ([_row("CLAIM", 30, " | run=r2"), _row("TERMINAL", 60, " | run=r2")], 60),
        ([_row("TERMINAL", 60, " | run=r3")], None),
        ([_row("TERMINAL", 60)], 60),
        ([_row("CLAIM", 30), _row("TERMINAL", 60)], 60),
        ([_row("CLAIM", 30), _row("CLAIM", 40), _row("TERMINAL", 60)], None),
    ],
)
def test_an_end_belongs_to_the_send(
    rows: list[dict[str, str]], end: int | None
) -> None:
    assert start_evidence(S, rows).end_at == _at(end)


@pytest.mark.parametrize(
    ("cells", "counts"),
    [
        (" | status=no-host | exit=75", True),
        (" | status=intake-refused | host=none | exit=2", True),
        (" | status=placed | host=h1 | exit=2", False),
        (" | state=queue-held", False),
    ],
)
def test_only_a_refused_start_is_a_failed_start(cells: str, counts: bool) -> None:
    found = start_evidence(S, [_row("STATUS", 60, cells)])
    assert found.failed_at == (_at(60) if counts else None)


def test_an_unreadable_row_makes_the_reading_unknown() -> None:
    rows = [_row("CLAIM", 30), {"row_type": "STATUS", "raw_row": "garbled"}]
    assert start_evidence(S, rows).claim_at is None
