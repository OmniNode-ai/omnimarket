# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reading that stays red for three hourly runs on one reason is handed to an owner (OMN-23588).

Readings stayed NOT_WORKING or UNKNOWN for days and ended as ledger rows nobody owned. The hourly run now
appends one ``MSG`` to the orchestrator, before it reads any piece, for each piece whose last three readings on the
ledger carried the same red reason, keyed by piece and reason, so a repeat appends nothing. A drill row never counts, and
a piece with no producer yet (``no-producer:``) is not a failure to own.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from omnimarket.models.model_reading import ModelReadingWindowCommand
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.handler_reading_writer import (
    HandlerReadingWriter,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelReadingOverlay
from tests.nodes.node_reading_writer_effect.reading_support import (
    LIVE_ORCHESTRATOR,
    RUN_AT,
    START,
    live_orchestrator_row,
    overlay_document,
    stamp,
)

pytestmark = pytest.mark.unit

HOUR = timedelta(hours=1)
STALE_6 = "stale-source:parity:no-row-in-129600s"
STALE_15 = "stale-source:terminals:no-row-in-3600s"


def _hourly_run(ledger: InMemoryLedger, hour: int) -> None:
    now = RUN_AT + hour * HOUR
    writer = HandlerReadingWriter(
        overlay=ModelReadingOverlay.model_validate(overlay_document()),
        source=ledger,
        appender=ledger,
        clock=lambda: now,
        pause=lambda _seconds: None,
    )
    result = writer.handle(
        ModelReadingWindowCommand(
            correlation_id=f"c-{hour}",
            window_start=START + hour * HOUR,
            pieces=(),
            write=True,
        )
    )
    assert result.status == "completed"


def _msgs(ledger: InMemoryLedger) -> list[str]:
    return [
        line
        for line in ledger.lines
        if " | MSG | " in line and f"from={LIVE_ORCHESTRATOR} " not in line
    ]


def _seeded_reading(
    piece: int,
    hours_before: int,
    *,
    verdict: str = "NOT_WORKING",
    reason: str,
    drill: bool = False,
) -> str:
    """A reading row an earlier hourly run wrote, by the cells the replay check and the escalation read."""
    window_start: datetime = START + (2 - hours_before) * HOUR
    cells = [
        "lane=reading-writer",
        "src=reading",
        "actor=node:node_reading_writer_effect",
        "model=none",
        f"piece={piece}",
        f"verdict={verdict}",
        "outcome=read",
        f"reason={reason}",
        f"window_start={stamp(window_start)}",
        f"key=seed-{piece}-{hours_before}",
    ]
    if drill:
        cells.append("drill=yes")
    return (
        f"{stamp(window_start + HOUR + timedelta(minutes=15))} | STATUS | "
        + " | ".join(cells)
        + " | text"
    )


def _third_run_after(history: list[str]) -> InMemoryLedger:
    ledger = InMemoryLedger([live_orchestrator_row(), *history])
    _hourly_run(ledger, 2)
    return ledger


def test_three_red_hourly_runs_give_one_msg_per_piece_and_a_fourth_none() -> None:
    ledger = InMemoryLedger([live_orchestrator_row()])
    _hourly_run(ledger, 0)
    _hourly_run(ledger, 1)
    _hourly_run(ledger, 2)
    assert _msgs(ledger) == []
    _hourly_run(ledger, 3)
    msgs = _msgs(ledger)
    assert len(msgs) == 2
    for piece, reason in ((6, STALE_6), (15, STALE_15)):
        (row,) = [m for m in msgs if f"piece={piece} " in m or f"piece={piece}|" in m]
        assert f"to={LIVE_ORCHESTRATOR} " in row
        assert reason in row
    _hourly_run(ledger, 4)
    assert len(_msgs(ledger)) == 2


def test_a_piece_with_no_producer_is_never_escalated() -> None:
    ledger = InMemoryLedger([live_orchestrator_row()])
    for hour in range(3):
        _hourly_run(ledger, hour)
    assert not [m for m in _msgs(ledger) if "no-producer" in m or "piece=1 " in m]


def test_a_drill_row_in_the_streak_gives_no_msg() -> None:
    history = [
        _seeded_reading(6, 3, reason=STALE_6),
        _seeded_reading(6, 2, reason=STALE_6, drill=True),
        _seeded_reading(6, 1, reason=STALE_6),
    ]
    ledger = _third_run_after(history)
    assert [m for m in _msgs(ledger) if "piece=6" in m] == []


def test_the_same_history_without_a_drill_row_gives_the_msg() -> None:
    history = [
        _seeded_reading(6, 3, reason=STALE_6),
        _seeded_reading(6, 2, reason=STALE_6),
        _seeded_reading(6, 1, reason=STALE_6),
    ]
    ledger = _third_run_after(history)
    assert len([m for m in _msgs(ledger) if "piece=6" in m]) == 1


def test_a_changed_reason_or_a_working_hour_breaks_the_streak() -> None:
    other = [
        _seeded_reading(6, 2, reason="stale-source:parity:no-row-in-1s"),
        _seeded_reading(6, 1, reason=STALE_6),
    ]
    assert [m for m in _msgs(_third_run_after(other)) if "piece=6" in m] == []
    green = [
        _seeded_reading(6, 2, reason=STALE_6),
        _seeded_reading(6, 1, verdict="WORKING", reason="parity-receipt-clean"),
    ]
    assert [m for m in _msgs(_third_run_after(green)) if "piece=6" in m] == []
