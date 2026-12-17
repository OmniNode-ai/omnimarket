# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closed-range or row-at read is judged fresh by one probe of the live tail (OMN-23280).

With an ``until`` the query node's watermark is the newest projected row stamped at or before
``until``, not the live edge, so a read of an old instant is old by construction. When ``until``
is older than now minus the bound, freshness is one ``limit=1`` read of the live tail: fresh is
ok, stale is stale. An open window keeps the watermark rule.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect.adapters import InMemoryEventSink
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderRequest,
)
from omnimarket.nodes.node_work_ledger_reader_effect.overlay import load_overlay

pytestmark = pytest.mark.unit

EXAMPLE = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_reader_effect/overlay.example.yaml"
)
TOPICS = {
    "reader_answered": "onex.evt.omnimarket.work-ledger-reader-answered.v1",
    "reader_refused": "onex.evt.omnimarket.work-ledger-reader-refused.v1",
}
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
AT = NOW - timedelta(days=2)
ROW = "2026-12-14T12:00:00Z | RULING | lane=l1 | ticket=OMN-1 | an old row"


class ProbeAwareRead:
    """The main read answers with an old watermark; a limit=1 read is the live-tail probe."""

    def __init__(self, probe_age: timedelta, main_age: timedelta) -> None:
        self._probe = ModelPointAnswer(
            lines=("tail",), matched=1, watermark=NOW - probe_age
        )
        self._main = ModelPointAnswer(lines=(ROW,), matched=1, watermark=NOW - main_age)
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        return self._probe if query.limit == 1 else self._main


def _reader(read: ProbeAwareRead) -> HandlerWorkLedgerReader:
    base = load_overlay({"ONEX_LEDGER_READER_OVERLAY": str(EXAMPLE)})
    return HandlerWorkLedgerReader(
        base.model_copy(update={"moved_readers": ("x",)}),
        read,
        InMemoryEventSink(),
        clock=lambda: NOW,
        topics=TOPICS,
    )


def _request(shape: str, **fields: object) -> ModelReaderRequest:
    if shape == "row-at":
        return ModelReaderRequest(
            reader="x", query=EnumReaderQuery.ROW_AT, at=AT, kinds=("RULING",)
        )
    return ModelReaderRequest(
        reader="x",
        query=EnumReaderQuery.ROWS,
        since=AT - timedelta(hours=1),
        until=AT,
        kinds=("RULING",),
        **fields,
    )


@pytest.mark.parametrize("shape", ["row-at", "closed-rows"])
def test_closed_read_with_a_fresh_probe_is_ok(shape: str) -> None:
    read = ProbeAwareRead(probe_age=timedelta(seconds=30), main_age=timedelta(days=2))
    result = _reader(read).handle(_request(shape))
    assert result.status is EnumReaderStatus.OK
    assert result.lines == (ROW,)
    probes = [q for q in read.requests if q.limit == 1]
    assert len(probes) == 1
    assert probes[0].until is None


@pytest.mark.parametrize("shape", ["row-at", "closed-rows"])
def test_closed_read_with_a_stale_probe_is_stale(shape: str) -> None:
    read = ProbeAwareRead(probe_age=timedelta(hours=3), main_age=timedelta(days=2))
    result = _reader(read).handle(_request(shape))
    assert result.status is EnumReaderStatus.STALE


def test_open_window_keeps_the_watermark_rule() -> None:
    read = ProbeAwareRead(probe_age=timedelta(seconds=30), main_age=timedelta(days=2))
    request = ModelReaderRequest(
        reader="x", query=EnumReaderQuery.ROWS, window_hours=24
    )
    result = _reader(read).handle(request)
    assert result.status is EnumReaderStatus.STALE
    assert [q for q in read.requests if q.limit == 1] == []


def test_until_inside_the_bound_keeps_the_watermark_rule() -> None:
    read = ProbeAwareRead(probe_age=timedelta(seconds=30), main_age=timedelta(days=2))
    request = ModelReaderRequest(
        reader="x",
        query=EnumReaderQuery.ROWS,
        since=NOW - timedelta(hours=1),
        until=NOW - timedelta(seconds=60),
    )
    result = _reader(read).handle(request)
    assert result.status is EnumReaderStatus.STALE
    assert [q for q in read.requests if q.limit == 1] == []
