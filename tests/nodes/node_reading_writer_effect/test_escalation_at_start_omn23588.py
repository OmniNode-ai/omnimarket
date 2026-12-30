# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Owner escalation runs at the START of handle(), before any piece is read (OMN-23588).

The escalation reads only reading rows already on the ledger: the last 3 non-drill reading rows
(STATUS, lane=reading-writer, src=reading) of a piece within 24 h of the run that share one red
reason (verdict NOT_WORKING or UNKNOWN, same reason= cell, no 'no-producer:' reason) give exactly
one MSG (to=orchestrator, key=piece-<n>-<reason token>). The windows need not be consecutive.
The MSG carries an id=<stamp>-reading-writer cell. A refused or error append is reported on
ModelReadingWindowResult.escalation as 'refused:<message>'.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
from typing import Any

import pytest

from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES
from omnimarket.models.model_reading import ModelReadingWindowCommand
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.handler_reading_writer import (
    HandlerReadingWriter,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelReadingOverlay
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.logic.work_ledger_judge import (
    judge_row,
)
from tests.nodes.node_reading_writer_effect.reading_support import (
    RUN_AT,
    START,
    live_orchestrator_row,
    overlay_document,
    stamp,
)

pytestmark = pytest.mark.unit

HOUR = timedelta(hours=1)
#: A ledger name the row grammar governs, so the judge applies every rule to the row.
GOVERNED_NAME = sorted(GOVERNED_LEDGER_NAMES)[0]
STALE_6 = "stale-source:parity:no-row-in-129600s"
STALE_15 = "stale-source:terminals:no-row-in-3600s"


def _reading_row(
    piece: int,
    window_start: datetime,
    *,
    verdict: str = "NOT_WORKING",
    reason: str,
    drill: bool = False,
) -> str:
    """A reading row an earlier hourly run wrote, by the cells the replay check and the escalation read."""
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
        f"key=seed-{piece}-{window_start.isoformat()}",
    ]
    if drill:
        cells.append("drill=yes")
    row_time = window_start + HOUR + timedelta(minutes=15)
    return f"{stamp(row_time)} | STATUS | " + " | ".join(cells) + " | text"


def _run_handle(
    ledger: InMemoryLedger,
    *,
    source: Any = None,
    hour: int = 2,
) -> Any:
    """Run handle() at hour offset from RUN_AT with window_start = START + hour * HOUR."""
    now = RUN_AT + hour * HOUR
    writer = HandlerReadingWriter(
        overlay=ModelReadingOverlay.model_validate(overlay_document()),
        source=source if source is not None else ledger,
        appender=ledger,
        clock=lambda: now,
        pause=lambda _seconds: None,
    )
    return writer.handle(
        ModelReadingWindowCommand(
            correlation_id=f"c-{hour}",
            window_start=START + hour * HOUR,
            pieces=(),
            write=True,
        )
    )


def _msgs(ledger: InMemoryLedger) -> list[str]:
    return [line for line in ledger.lines if " | MSG | " in line]


def _piece_msgs(ledger: InMemoryLedger, piece: int) -> list[str]:
    return [
        m for m in _msgs(ledger) if f"piece={piece} " in m or f"piece={piece}|" in m
    ]


#: The windows an hourly unit killed at its time limit left behind: how many pieces each one wrote.
WINDOW_SIZES = (10, 15, 2, 18)


def _history() -> list[str]:
    """Four earlier windows of 10, 15, 2 and 18 readings (hours 8, 6, 4 and 2 before the run's window).

    Piece 6 is red on one reason in the first, third and fourth window and absent from the second, so its three
    red rows are written and not consecutive. Piece 2 is red in the same three windows on three different reasons.
    """
    rows: list[str] = [live_orchestrator_row()]
    for index, size in enumerate(WINDOW_SIZES):
        window = START - (8 - 2 * index) * HOUR
        pieces: list[tuple[int, str, str]] = []
        if index != 1:
            pieces.append((6, "NOT_WORKING", STALE_6))
            pieces.append((2, "NOT_WORKING", f"stale-source:other:no-row-in-{index}s"))
        pieces += [(100 + n, "WORKING", "clean") for n in range(size - len(pieces))]
        rows += [
            _reading_row(piece, window, verdict=verdict, reason=reason)
            for piece, verdict, reason in pieces
        ]
    return rows


class _RaisingSource:
    """Answers the escalation's reads and raises on every piece read."""

    def __init__(self, ledger: InMemoryLedger) -> None:
        self._ledger = ledger

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        if query.row_type == "STATUS" and query.lane != "reading-writer":
            raise RuntimeError(f"source read blocked for lane={query.lane}")
        return self._ledger.read(query)


def test_escalation_row_passes_judge_row() -> None:
    """Three consecutive red rows on the ledger: the base appends a MSG too, but one the judge refuses."""
    ledger = InMemoryLedger(
        [
            live_orchestrator_row(),
            *[
                _reading_row(6, START + step * HOUR, reason=STALE_6)
                for step in (-1, 0, 1)
            ],
        ]
    )
    before = "\n".join(ledger.lines)
    result = _run_handle(ledger)
    assert result.status == "completed"
    (msg,) = _piece_msgs(ledger, 6)
    assert f"id={stamp(RUN_AT + 2 * HOUR)}-reading-writer" in msg
    verdict = judge_row(msg, before, GOVERNED_NAME)
    assert verdict.verdict.name == "ACCEPT", verdict.reason


def test_escalation_row_of_partial_windows_passes_judge_row() -> None:
    ledger = InMemoryLedger(_history())
    before = "\n".join(ledger.lines)
    _run_handle(ledger)
    (msg,) = _piece_msgs(ledger, 6)
    assert judge_row(msg, before, GOVERNED_NAME).verdict.name == "ACCEPT"


def test_partial_windows_non_consecutive_give_one_msg() -> None:
    ledger = InMemoryLedger(_history())
    _run_handle(ledger)
    assert len(_piece_msgs(ledger, 6)) == 1
    assert _piece_msgs(ledger, 2) == []


def test_a_repeat_run_appends_no_second_msg() -> None:
    ledger = InMemoryLedger(_history())
    _run_handle(ledger)
    _run_handle(ledger, hour=3)
    assert len(_piece_msgs(ledger, 6)) == 1


def test_escalation_survives_later_piece_reads_raising() -> None:
    ledger = InMemoryLedger(_history())
    with contextlib.suppress(RuntimeError):
        _run_handle(ledger, source=_RaisingSource(ledger))
    assert len(_piece_msgs(ledger, 6)) == 1
    assert _piece_msgs(ledger, 2) == []


def test_a_refused_append_is_named_in_the_result() -> None:
    ledger = InMemoryLedger(_history())
    ledger.append_status = "refused"
    result = _run_handle(ledger)
    assert result.escalation.startswith("refused:")
