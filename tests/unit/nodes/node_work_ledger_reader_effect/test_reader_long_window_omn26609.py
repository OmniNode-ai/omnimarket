# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rows read over the query node's declared maximum window is read in parts (OMN-26609).

Every read here goes through the real query handler over an in-memory ledger, with the request and
answer in their wire form, so the node's own window refusal is what the reader meets.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.work_ledger_query_topics import work_ledger_query_max_window
from omnimarket.models.work_ledger_query import ModelWorkLedgerQueryRequest
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    _request,
    answer_from_json,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderRequest,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    CORRELATION,
    NOW,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    reader,
)

pytestmark = pytest.mark.unit

LONGEST = work_ledger_query_max_window()


def _line(at: datetime, lane: str) -> str:
    return f"{at:%Y-%m-%dT%H:%M:%SZ} | CLAIM | lane={lane} | ticket=OMN-1"


# Rows across 90 days, one of them exactly on the cut between the first two parts of a 90 day read.
AGES = (
    timedelta(days=89),
    timedelta(days=90) - LONGEST,
    timedelta(days=45),
    timedelta(days=20),
    timedelta(hours=1),
)
ROWS = [_line(NOW - age, f"lane-{index}") for index, age in enumerate(AGES)]


class NodeRead:
    """The read port over the real query handler; records each request it is sent."""

    def __init__(self, fail_from: int | None = None) -> None:
        ledger = InMemoryWorkLedgerQueryReader(now=lambda: NOW - timedelta(minutes=1))
        for index, line in enumerate(ROWS):
            ledger.ingest({"row_id": f"row-{index}", "raw_row": line})
        self._node = HandlerWorkLedgerQuery(reader=ledger, now=lambda: NOW)
        self._fail_from = fail_from
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        if self._fail_from is not None and len(self.requests) >= self._fail_from:
            return ModelPointAnswer(error="TimeoutError: the node did not answer")
        correlation_id = str(CORRELATION)
        answer = self._node.handle(
            ModelWorkLedgerQueryRequest.model_validate(_request(query, correlation_id))
        )
        return answer_from_json(answer.model_dump(mode="json"), correlation_id)

    def windows(self) -> list[timedelta]:
        return [(q.until or NOW) - (q.since or NOW) for q in self.requests]


def _since(since: datetime, until: datetime | None = None) -> ModelReaderRequest:
    return ModelReaderRequest(
        reader="rows", query=EnumReaderQuery.ROWS, since=since, until=until
    )


@pytest.mark.parametrize(
    "since",
    [
        NOW - timedelta(days=90),
        # far before the first row: the parts that hold no row are still read
        NOW - timedelta(days=200),
        NOW - timedelta(days=90, microseconds=-250_000),
    ],
)
def test_a_since_read_over_the_maximum_returns_every_row_once(since: datetime) -> None:
    node = NodeRead()

    result = reader(node).handle(_since(since))

    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == ROWS
    assert result.matched == len(ROWS)
    assert len(node.requests) > 1
    assert max(node.windows()) <= LONGEST


def test_a_since_and_until_range_over_the_maximum_is_read_in_parts() -> None:
    node = NodeRead()

    result = reader(node).handle(
        _since(NOW - timedelta(days=90), NOW - timedelta(days=10))
    )

    assert result.status is not EnumReaderStatus.UNREADABLE, result.reason
    assert list(result.lines) == ROWS[:4]
    assert max(node.windows()) <= LONGEST
    # the closed range is followed by the live-tail probe, a read of one row
    parts = [q for q in node.requests if q.limit is None]
    assert parts[-1].until == NOW - timedelta(days=10)


def test_a_part_that_is_not_read_makes_the_whole_read_unreadable() -> None:
    node = NodeRead(fail_from=2)

    result = reader(node).handle(_since(NOW - timedelta(days=90)))

    assert result.status is EnumReaderStatus.UNREADABLE
    assert result.lines == ()
    assert result.reason.startswith("node-read-failed-timeout")
    # the part is asked again as often as the overlay declares, and no later part is asked
    assert len(node.requests) == 3


def test_a_read_just_under_the_maximum_names_its_end() -> None:
    node = NodeRead()

    reader(node).handle(_since(NOW - LONGEST + timedelta(seconds=1)))

    assert [q.until for q in node.requests] == [NOW]


def test_a_short_since_read_is_one_read_with_no_end() -> None:
    node = NodeRead()

    reader(node).handle(_since(NOW - timedelta(days=2)))

    assert [(q.since, q.until) for q in node.requests] == [
        (NOW - timedelta(days=2), None)
    ]


@pytest.mark.parametrize("days", [90, 20])
def test_a_shorter_settings_maximum_is_read_from_the_refusal(
    days: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = tmp_path / "overlay.yaml"
    settings.write_text(
        "default_rows_window_days: 3\nmax_rows_window_days: 7\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_LEDGER_QUERY_OVERLAY", str(settings))
    node = NodeRead()
    since = NOW - timedelta(days=days)

    result = reader(node).handle(_since(since))

    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == [
        line for line, age in zip(ROWS, AGES, strict=True) if age <= NOW - since
    ]
    # one read learns the number, every later one stays inside it
    refused_at = 1
    assert max(node.windows()[refused_at:]) <= timedelta(days=7)
