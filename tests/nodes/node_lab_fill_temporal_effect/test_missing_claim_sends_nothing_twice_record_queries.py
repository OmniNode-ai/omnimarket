# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: what the fill asks the work record is what the query node answers.

Each query is built by its real reader and put to the query node's real request model and handler over a stand-in
store. Nothing is published and no deployed node is called.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.events.model_ledger_row_event import work_ledger_row_id
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_history import (
    ledger_history_reader,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import full_reader

pytestmark = pytest.mark.unit

# The real clock: the reader takes its upper mark from it when its caller names none.
# Noon of yesterday, given to the reader as its clock: a read a few hours back stays inside one day of the record,
# whatever hour the test runs at.
NOW = (datetime.now(UTC) - timedelta(days=1)).replace(
    hour=12, minute=0, second=0, microsecond=0
)
_CONFIG = {
    "command_env": "READ",
    "command_args": [],
    "timeout_seconds": 60,
    "row_limit": 4000,
}


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(
    kind: str, lane: str, at: datetime, more: str = ""
) -> ModelWorkLedgerRowRecord:
    raw = f"{_stamp(at)} | {kind} | lane={lane}{more}"
    return ModelWorkLedgerRowRecord(
        row_id=work_ledger_row_id(raw),
        row_ts=at,
        row_type=kind,
        row_lane=lane,
        text=raw,
        raw_row=raw,
        source="onex-ledger",
        projected_at=at,
    )


class _Store:
    def __init__(self, records: list[ModelWorkLedgerRowRecord]) -> None:
        self.records = records

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return tuple(
            r
            for r in self.records
            if (since is None or r.row_ts >= since) and r.row_ts <= until
        )

    def read_parity_receipts(
        self, *, since: datetime, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return ()

    def freshness(self, *, until: datetime) -> tuple[datetime | None, datetime | None]:
        shown = [r.row_ts for r in self.records if r.row_ts <= until]
        newest = max(shown, default=None)
        return newest, newest


class _Node:
    """The read command: its answer is the real handler's, a refusal is a failed command."""

    def __init__(self, records: list[ModelWorkLedgerRowRecord]) -> None:
        self.handler = HandlerWorkLedgerQuery(reader=_Store(records))
        self.asked: list[dict[str, Any]] = []
        self.refused: list[str] = []
        self.spoil: Callable[[dict[str, Any], dict[str, Any]], str | None] = (
            lambda _query, _answer: None
        )

    def __call__(
        self, argv: list[str], *, input: str, **_: Any
    ) -> subprocess.CompletedProcess[str]:
        query = json.loads(input)
        self.asked.append(query)
        request = ModelWorkLedgerQueryRequest.model_validate(
            {**query, "correlation_id": str(uuid4())}
        )
        answer = json.loads(self.handler.handle(request).model_dump_json())
        said = self.spoil(query, answer)
        if said is None and answer["status"] != "ok":
            refusal = answer.get("refusal") or {}
            said = str(refusal.get("suggestion") or answer.get("error"))
        if said is not None:
            self.refused.append(said)
            return subprocess.CompletedProcess(argv, 1, "", said)
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")


def _node(monkeypatch: pytest.MonkeyPatch, *records: ModelWorkLedgerRowRecord) -> _Node:
    node = _Node(list(records))
    monkeypatch.setattr(fill.subprocess, "run", node)
    return node


def _read(sent: dict[str, datetime], row_limit: int = 4000) -> dict[str, Any]:
    reader = full_reader(
        {**_CONFIG, "row_limit": row_limit}, {"READ": "read"}, lambda: NOW
    )
    return dict(reader(sent))


@pytest.mark.parametrize("row_limit", [4000, 1])
def test_missing_claim_sends_nothing_twice_reader_is_answered_to_the_last_page(
    monkeypatch: pytest.MonkeyPatch, row_limit: int
) -> None:
    sent_at = NOW - timedelta(hours=1)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-a", sent_at),
        _record("TERMINAL", "q-a", sent_at + timedelta(minutes=1)),
        _record("CLAIM", "q-b", sent_at + timedelta(minutes=2)),
    )
    found = _read({"q-a": sent_at, "q-b": sent_at + timedelta(seconds=1)}, row_limit)
    assert node.refused == []
    assert sorted(found) == ["q-a", "q-b"]
    # A row at the very instant of the earliest send is read.
    assert found["q-a"].evidence.claim_at == sent_at
    assert found["q-a"].evidence.end_at == sent_at + timedelta(minutes=1)
    assert found["q-b"].evidence.claim_at == sent_at + timedelta(minutes=2)
    assert all(query["since"] for query in node.asked)
    assert len({query["until"] for query in node.asked if "cursor" in query}) <= 1
    if row_limit == 1:
        assert [("cursor" in query) for query in node.asked].count(True) >= 2


@pytest.mark.parametrize(
    "fault", ["cut", "refused", "moved-mark", "no-mark", "drift", "short"]
)
def test_missing_claim_sends_nothing_twice_a_broken_second_page_is_no_reading(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    sent_at = NOW - timedelta(hours=1)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-a", sent_at),
        _record("TERMINAL", "q-a", sent_at + timedelta(minutes=1)),
    )

    def spoil(query: dict[str, Any], answer: dict[str, Any]) -> str | None:
        if "cursor" not in query:
            return None
        if fault == "refused":
            return "the store is away"
        if fault == "cut":
            answer["truncated"] = True
        elif fault == "drift":
            answer["matched"] += 1
        elif fault == "short":
            answer["rows"] = []
        elif fault == "moved-mark":
            answer["window_until"] = _stamp(NOW + timedelta(hours=1))
        else:
            del answer["window_until"]
        return None

    node.spoil = spoil
    assert _read({"q-a": sent_at}, row_limit=1) == {}
    assert any("cursor" in query for query in node.asked)


def _bounded(node: _Node, spoil: Callable[[dict[str, Any]], None]) -> None:
    """``spoil`` changes every later page; a reader that never stops asking fails here instead of hanging."""

    def apply(query: dict[str, Any], answer: dict[str, Any]) -> str | None:
        assert len(node.asked) <= 6, "the reader goes on asking"
        if "cursor" in query:
            spoil(answer)
        return None

    node.spoil = apply


def test_missing_claim_sends_nothing_twice_a_repeated_row_hides_no_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_at = NOW - timedelta(hours=1)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-a", sent_at + timedelta(minutes=1)),
        _record("STATUS", "q-a", sent_at + timedelta(minutes=2)),
    )
    first: list[dict[str, Any]] = []
    missed: list[dict[str, Any]] = []

    def spoil(query: dict[str, Any], answer: dict[str, Any]) -> str | None:
        if "cursor" not in query:
            first.extend(answer["rows"])
        else:
            missed.extend(answer["rows"])
            answer["rows"] = list(first)
        return None

    node.spoil = spoil
    found = _read({"q-a": sent_at}, row_limit=1)
    # The total still adds up, so only the repeated row shows that one row is missing.
    assert len(first) == len(missed) == 1
    assert first != missed
    assert found == {}


def test_missing_claim_sends_nothing_twice_a_cursor_that_does_not_move_is_no_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_at = NOW - timedelta(hours=1)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-a", sent_at),
        _record("TERMINAL", "q-a", sent_at + timedelta(minutes=1)),
    )
    held: list[str] = []

    def spoil(answer: dict[str, Any]) -> None:
        held.append(node.asked[-1]["cursor"])
        answer["rows"], answer["next_cursor"] = [], held[0]

    _bounded(node, spoil)
    assert _read({"q-a": sent_at}, row_limit=1) == {}
    assert len(node.asked) == 2


def test_missing_claim_sends_nothing_twice_a_cursor_that_comes_again_is_no_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_at = NOW - timedelta(hours=1)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-a", sent_at),
        _record("STATUS", "q-a", sent_at + timedelta(minutes=1)),
        _record("TERMINAL", "q-a", sent_at + timedelta(minutes=2)),
    )

    def spoil(answer: dict[str, Any]) -> None:
        if len(node.asked) == 3:
            answer["rows"], answer["next_cursor"] = [], node.asked[1]["cursor"]

    _bounded(node, spoil)
    assert _read({"q-a": sent_at}, row_limit=1) == {}
    assert len(node.asked) == 3


def test_missing_claim_sends_nothing_twice_rows_one_character_apart_are_two_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_at = NOW - timedelta(hours=1)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-a", sent_at + timedelta(minutes=1), " | run=r1"),
        _record("CLAIM", "q-a", sent_at + timedelta(minutes=1), " | run=r2"),
        _record("TERMINAL", "q-a", sent_at + timedelta(minutes=2), " | run=r2"),
    )
    found = _read({"q-a": sent_at}, row_limit=1)
    assert len(node.asked) == 3
    assert found["q-a"].evidence.claim_at == sent_at + timedelta(minutes=1)
    assert found["q-a"].evidence.end_at == sent_at + timedelta(minutes=2)


def test_missing_claim_sends_nothing_twice_a_row_of_another_lane_is_not_taken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_at = NOW - timedelta(hours=1)
    node = _node(monkeypatch, _record("CLAIM", "q-a-2", sent_at))

    def spoil(_query: dict[str, Any], answer: dict[str, Any]) -> str | None:
        assert answer["rows"] == []
        stray = _record("CLAIM", "q-a-2", sent_at).model_dump(mode="json")
        answer["rows"], answer["matched"] = [stray], 1
        return None

    node.spoil = spoil
    assert _read({"q-a": sent_at})["q-a"].evidence.claim_at is None


def test_missing_claim_sends_nothing_twice_a_refused_part_leaves_the_good_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
        handler_record_reading as fill,
    )

    sent_at = NOW - timedelta(hours=1)
    node = _node(monkeypatch, _record("CLAIM", "q-a", sent_at))
    node.spoil = lambda query, _answer: (
        "the store is away" if "q-bad" in query["lanes"] else None
    )
    monkeypatch.setattr(fill, "_LANES_A_READ", 1)
    assert sorted(_read({"q-a": sent_at, "q-bad": sent_at})) == ["q-a"]


def test_missing_claim_sends_nothing_twice_an_old_send_is_read_day_by_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, new = NOW - timedelta(days=3), NOW - timedelta(minutes=5)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-old", old),
        _record("TERMINAL", "q-old", old + timedelta(days=1)),
        _record("CLAIM", "q-new", new),
    )
    found = _read({"q-old": old, "q-new": new})
    assert found["q-old"].evidence.claim_at == old
    assert found["q-old"].evidence.end_at == old + timedelta(days=1)
    assert found["q-new"].evidence.claim_at == new
    spans = [
        (
            datetime.fromisoformat(query["since"]),
            datetime.fromisoformat(query["until"]),
        )
        for query in node.asked
    ]
    assert all(
        timedelta(0) <= until - since < timedelta(days=1) for since, until in spans
    )
    assert spans[0][0] == old
    assert all(
        later[0] == earlier[1] + timedelta(seconds=1)
        for earlier, later in pairwise(spans)
    )
    # One day that is not read leaves the whole part unread.
    node.spoil = lambda query, _answer: (
        "the store is away" if query["since"] == _stamp(old) else None
    )
    assert _read({"q-old": old, "q-new": new}) == {}


def test_missing_claim_sends_nothing_twice_a_span_over_the_row_bound_is_halved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_at = NOW - timedelta(hours=8)
    node = _node(
        monkeypatch,
        _record("CLAIM", "q-a", sent_at),
        _record("TERMINAL", "q-a", NOW - timedelta(minutes=1)),
    )

    def spoil(query: dict[str, Any], _answer: dict[str, Any]) -> str | None:
        span = datetime.fromisoformat(query["until"]) - datetime.fromisoformat(
            query["since"]
        )
        if span > timedelta(hours=3):
            return "the read would take over 50000 rows from the store"
        return None

    node.spoil = spoil
    found = _read({"q-a": sent_at})
    assert found["q-a"].evidence.claim_at == sent_at
    assert found["q-a"].evidence.end_at == NOW - timedelta(minutes=1)


def test_missing_claim_sends_nothing_twice_every_query_of_the_fill_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = _node(monkeypatch, _record("TERMINAL", "q-a", NOW - timedelta(hours=2)))
    since = NOW - timedelta(hours=3)
    _read({"q-a": since})
    fill._empty_ticket_counts(_CONFIG, ["read"], since)
    fill._newest_ticket_terminal(_CONFIG, ["read"], "OMN-1", since, 50)
    fill._rows_between(_CONFIG, ["read"], since, NOW)
    fill._status_rows(_CONFIG, ["read"], since, NOW)
    ledger_history_reader({"lane_rows": _CONFIG}, {"READ": "read"})(since, 60)
    ledger_history_reader({"lane_rows": _CONFIG}, {"READ": "read"}, kinds=("MSG",))(
        since, 60
    )
    assert node.refused == []
    assert len(node.asked) >= 7
