# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The front page cycle reads the ledger's day windows several at a time (OMN-26662).

One read command per window, one after another, did not fit the cycle's deadline on a month of rows.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_floor_simple_effect.handlers import (
    handler_floor_simple_tick as tick,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
)

pytestmark = pytest.mark.unit

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _query(row_type: str, days: int) -> ModelLedgerQuery:
    return ModelLedgerQuery(
        since=NOW - timedelta(days=days), until=NOW, row_type=row_type, lane=None
    )


def _overlay() -> Any:
    return SimpleNamespace(
        handoff_refusals=SimpleNamespace(controller_lane="landing-controller")
    )


class _MeetingSource:
    """Each read waits for a second one to be open at the same moment, so one-after-another reading times out."""

    def __init__(self) -> None:
        self._both = threading.Barrier(2, timeout=5)
        self.windows: list[tuple[str, datetime, datetime]] = []

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        self.windows.append((query.row_type, query.since, query.until))
        self._both.wait()
        if query.row_type == "STATUS":
            return ModelLedgerRead(error="read-command-exit-1")
        return ModelLedgerRead()


def test_the_cycle_reads_windows_at_the_same_time_and_keeps_answer_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _MeetingSource()
    seen: list[Any] = []

    def facts(batch: Any, overlay: Any, now: datetime) -> Any:
        seen.extend(batch.read_many([_query("RULING", 2), _query("STATUS", 2)]))
        return None

    monkeypatch.setattr(tick, "read_ledger_facts", facts)
    handler = tick.HandlerFloorSimpleTick(ledger_source=source)

    runtime: Any = None
    handler._read_ledger(runtime, _overlay(), {}, NOW)

    assert [answer.error for answer in seen] == [None, "read-command-exit-1"]
    rulings = sorted(w for w in source.windows if w[0] == "RULING")
    assert [(since, until) for _, since, until in rulings] == [
        (NOW - timedelta(days=2), NOW - timedelta(days=1)),
        (NOW - timedelta(days=1), NOW),
    ]


def test_the_msg_rows_of_every_lane_are_asked_by_the_controller_lane_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A day of every lane's MSG rows is several times the read node's answer bound."""
    asked: set[tuple[str, str | None, str | None]] = set()

    class Recording:
        def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
            asked.add((query.row_type, query.lane, query.term))
            return ModelLedgerRead()

    def facts(batch: Any, overlay: Any, now: datetime) -> Any:
        batch.read_many(
            [
                _query("MSG", 1),
                _query("STATUS", 1),
                _query("MSG", 1).model_copy(update={"lane": "seam-deadline"}),
            ]
        )

    monkeypatch.setattr(tick, "read_ledger_facts", facts)
    handler = tick.HandlerFloorSimpleTick(ledger_source=Recording())
    runtime: Any = None

    handler._read_ledger(runtime, _overlay(), {}, NOW)

    assert asked == {
        ("MSG", None, "landing-controller"),
        ("STATUS", None, None),
        ("MSG", "seam-deadline", None),
    }
