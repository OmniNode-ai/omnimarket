# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Several request shapes polling the ledger each keep their held read (OMN-26152).

On dev every window read logged ``path=rebuilt``: the pollers ask for more distinct window shapes
(lane, kinds, term) than the held reads' capacity, so each insert evicted the shape that would be
asked next and the append path never ran. Each shape must find its hold again and read only the
rows appended since.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 10, 3, 0, 0, tzinfo=UTC)
LANES = tuple(f"lane-{n}" for n in range(6))


class _Clock:
    def __init__(self) -> None:
        self.value = NOW

    def __call__(self) -> datetime:
        return self.value

    def tick(self) -> None:
        self.value += timedelta(seconds=1)


def _row(minute: int, lane: str) -> str:
    return f"2026-11-09T10:{minute:02d}:00Z | STATUS | lane={lane} | scenario=r{minute} | green"


def _ask(lane: str) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "query": EnumWorkLedgerQueryKind.ROWS,
            "lane": lane,
        }
    )


def test_every_polling_shape_extends_its_held_read_after_its_first_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = _Clock()
    reader = InMemoryWorkLedgerQueryReader(now=clock)
    for n, lane in enumerate(LANES):
        clock.tick()
        assert reader.ingest({"row_id": f"seed-{n}", "raw_row": _row(n, lane)})
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)
    with caplog.at_level(logging.INFO):
        for lane in LANES:
            node.handle(_ask(lane))
        caplog.clear()
        for cycle in range(3):
            clock.tick()
            assert reader.ingest(
                {"row_id": f"new-{cycle}", "raw_row": _row(20 + cycle, LANES[0])}
            )
            for lane in LANES:
                node.handle(_ask(lane))
    paths = [
        r.getMessage().split("path=")[1].split()[0]
        for r in caplog.records
        if "work ledger window read" in r.getMessage()
    ]
    assert paths == ["extended"] * (3 * len(LANES))
