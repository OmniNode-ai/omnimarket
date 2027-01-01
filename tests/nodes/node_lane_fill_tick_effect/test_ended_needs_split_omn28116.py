# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Needs-split ended jobs keep a line out of the queue until the criteria change."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.queue_backfill import (
    ModelQueueBackfillRequest,
    criteria_fingerprint,
)
from omnimarket.nodes.node_lane_fill_tick_effect import (
    runtime_floor_backfill,
    runtime_floor_history,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_ended_job import (
    HandlerEndedJob,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_ended_job import (
    ModelEndedJobRows,
)
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)

pytestmark = pytest.mark.unit

CRITERIA = ["AC1: the change does its thing -- falsifier: pytest"]
SPRINT_LANE = "q-sprint-omn-9001"
TRACKER_LANE = "q-tracker-omn-9001"


def _fact(**changes: Any) -> dict[str, Any]:
    fact: dict[str, Any] = {
        "id": "OMN-9001",
        "title": "t",
        "repo": "omnimarket",
        "fix_site": "omnimarket@dev:src/omnimarket/__init__.py",
        "criteria": CRITERIA,
    }
    fact.update(changes)
    return fact


def _job(
    minute: int,
    *,
    needs_split: bool = False,
    changed_nothing: bool = True,
    criteria: Sequence[str] = CRITERIA,
    lane: str = SPRINT_LANE,
    fingerprint: str | None = None,
) -> dict[str, Any]:
    return {
        "lane": lane,
        "ended_at": f"2026-12-22T01:{minute:02d}:00Z",
        "changed_nothing": changed_nothing,
        "needs_split": needs_split,
        "criteria_fingerprint": criteria_fingerprint(criteria)
        if fingerprint is None
        else fingerprint,
    }


def _derive(**request: Any) -> Any:
    return HandlerQueueBackfill().handle(
        ModelQueueBackfillRequest.model_validate(request)
    )


def test_t1_needs_split_same_text_gives_no_line() -> None:
    result = _derive(sprint_tickets=[_fact(ended_jobs=[_job(1, needs_split=True)])])
    assert result.lines == []
    assert [(s.ticket, s.reason) for s in result.skipped] == [
        ("OMN-9001", "needs-split")
    ]


def test_t2_needs_split_changed_criterion_derives() -> None:
    result = _derive(
        sprint_tickets=[
            _fact(ended_jobs=[_job(1, needs_split=True, criteria=["AC1: older words"])])
        ]
    )
    assert [line.lane for line in result.lines] == [SPRINT_LANE]


def test_t3_newer_job_that_changed_derives() -> None:
    result = _derive(
        sprint_tickets=[
            _fact(
                ended_jobs=[_job(1, needs_split=True), _job(2, changed_nothing=False)]
            )
        ]
    )
    assert [line.lane for line in result.lines] == [SPRINT_LANE]


def test_t4_needs_split_other_line_name_derives() -> None:
    result = _derive(
        sprint_tickets=[
            _fact(ended_jobs=[_job(1, needs_split=True, lane=TRACKER_LANE)])
        ]
    )
    assert [line.lane for line in result.lines] == [SPRINT_LANE]


def test_t5_empty_fingerprint_derives() -> None:
    result = _derive(
        sprint_tickets=[_fact(ended_jobs=[_job(1, needs_split=True, fingerprint="")])]
    )
    assert [line.lane for line in result.lines] == [SPRINT_LANE]


def test_t5_ticket_without_criteria_is_named_for_its_criteria() -> None:
    result = _derive(
        sprint_tickets=[
            _fact(criteria=[], ended_jobs=[_job(1, needs_split=True, fingerprint="")])
        ]
    )
    assert [(s.ticket, s.reason) for s in result.skipped] == [
        ("OMN-9001", "no-criteria")
    ]


def test_t6_tracker_row_needs_split() -> None:
    result = _derive(
        tracker_rows=[
            {
                "row_id": "R1",
                "label": "STALLED",
                "ticket": _fact(
                    ended_jobs=[_job(1, needs_split=True, lane=TRACKER_LANE)]
                ),
            }
        ]
    )
    assert result.lines == []
    assert [(s.ticket, s.reason) for s in result.skipped] == [
        ("OMN-9001", "needs-split")
    ]


AT = datetime(2026, 12, 22, 1, 0)
CLAIM = "closes-CLAIM=2026-12-22T00:30:00Z"
SPLIT = "outcome=needs-split"


class _Queue:
    """The stored loads of the line: when, and which criterion text."""

    def __init__(self, *loads: tuple[str, str]) -> None:
        self._loads = json.dumps(loads)

    def document(self, key: str) -> str:
        return self._loads if key.startswith(runtime_floor_history.READ_PREFIX) else ""


ONE_LOAD = _Queue(("2026-12-22T00:29:00Z", "A"))


def _row(second: int, *cells: str) -> str:
    at = (AT + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return " | ".join(
        (at, "TERMINAL", f"lane={SPRINT_LANE}", "ticket=OMN-9001", *cells)
    )


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([(CLAIM, SPLIT)], True),
        ([("closes-claim=2026-12-22T00:30:00Z", SPLIT)], True),
        ([(CLAIM, "run=r1", SPLIT), (CLAIM, "run=r1")], True),
        ([(CLAIM, SPLIT), (CLAIM, "run=r1")], True),
        ([(SPLIT,)], False),
        ([("run=r1", SPLIT)], False),
        ([("closes-CLAIM=", SPLIT)], False),
        ([("closes-CLAIM=yesterday", SPLIT)], False),
        ([(CLAIM, SPLIT), ("run=r2",)], False),
        ([("run=r1", SPLIT), (CLAIM, "run=r1")], False),
        ([(CLAIM, SPLIT), ("closes-CLAIM=2026-12-22T00:45:00Z",)], False),
        ([(CLAIM, "run=r1", SPLIT), (CLAIM, "run=r2")], False),
        ([(CLAIM, SPLIT), (CLAIM, "outcome=done")], False),
        ([(CLAIM, SPLIT), (CLAIM, "outcome=unknown")], False),
        ([("closes-CLAIM=2026-12-22T01:00:00Z", SPLIT)], True),
        ([("closes-CLAIM=2026-12-22T01:00:01Z", SPLIT)], False),
        ([("closes-CLAIM=2026-12-32T00:30:00Z", SPLIT)], False),
        ([(CLAIM, "closes-claim=2026-12-22T00:31:00Z", SPLIT)], False),
        ([(CLAIM, "closes-CLAIM=2026-12-22T00:31:00Z", SPLIT)], False),
        ([(CLAIM, CLAIM, SPLIT)], False),
        ([(CLAIM, "run=r1", "run=r2", SPLIT)], False),
    ],
)
def test_only_rows_of_one_named_job_need_a_split(
    rows: list[tuple[str, ...]], expected: bool
) -> None:
    lines = [_row(4 * n, *cells) for n, cells in enumerate(rows)]
    jobs = runtime_floor_history.ended_jobs(lines, ONE_LOAD, 60)["OMN-9001"]
    assert [job.needs_split for job in jobs] == [expected]


@pytest.mark.parametrize(
    ("loads", "expected"),
    [
        ([("2026-12-22T00:29:00Z", "A")], True),
        ([("2026-12-22T00:10:00Z", "A"), ("2026-12-22T00:29:00Z", "B")], True),
        ([("2026-12-22T00:29:00Z", "A"), ("2026-12-22T01:00:02Z", "B")], False),
        ([("2026-12-22T00:29:00Z", "A"), ("2026-12-22T00:45:00Z", "B")], False),
        ([("2026-12-22T00:29:00Z", "A"), ("2026-12-22T01:30:00Z", "B")], True),
        ([("2026-12-22T00:45:00Z", "B")], False),
        (
            [
                ("2026-12-22T00:29:00Z", "A"),
                ("2026-12-22T00:45:00Z", "B"),
                ("2026-12-22T01:00:02Z", "A"),
            ],
            False,
        ),
        ([("2026-12-22T00:29:00Z", "A"), ("2026-12-22T00:45:00Z", "A")], False),
        ([("2026-12-22T00:30:00Z", "A")], False),
        ([("2026-12-22T00:29:00Z", "A"), ("2026-12-22T00:30:00Z", "B")], False),
        ([("2026-12-22T00:29:00Z", "A"), ("soon", "A")], False),
    ],
    ids=[
        "one-load",
        "loaded-twice-before",
        "loaded-again-before-the-relay-row",
        "loaded-again-while-it-ran",
        "loaded-again-after",
        "no-load-before-the-start",
        "another-text-between-two-equal-ones",
        "the-same-text-again-while-it-ran",
        "loaded-in-the-second-of-the-start",
        "loaded-again-in-the-second-of-the-start",
        "a-load-without-a-time",
    ],
)
def test_a_load_while_the_job_ran_leaves_its_text_unknown(
    loads: list[tuple[str, str]], expected: bool
) -> None:
    lines = [_row(0, CLAIM, SPLIT), _row(4, CLAIM, "run=r1")]
    jobs = runtime_floor_history.ended_jobs(lines, _Queue(*loads), 60)["OMN-9001"]
    assert [job.needs_split for job in jobs] == [expected]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"rsd-check": "NO-CHANGE"}, True),
        ({"rsd-check": "NO-CHANGE", "pr": "omnimarket#1"}, True),
        ({"pr": ""}, True),
        ({"outcome": "handed-off"}, False),
        ({"handed_to": ""}, True),
        ({}, True),
    ],
    ids=[
        "rsd-no-change",
        "rsd-no-change-beside-a-pr",
        "empty-pr",
        "handed-off",
        "empty-handed-to",
        "none",
    ],
)
def test_t10_changed_nothing_as_before(row: dict[str, str], expected: bool) -> None:
    reading = HandlerEndedJob().handle(ModelEndedJobRows(rows=(row,)))
    assert reading.changed_nothing is expected


def test_t11_named_skips_names_needs_split() -> None:
    assert "needs-split" in runtime_floor_backfill._NAMED_SKIPS


def test_the_newest_load_outside_the_kept_ones_counts_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Newest(_Queue):
        def document(self, key: str) -> str:
            if key.startswith(runtime_floor_history.LOADED_AT_PREFIX):
                return "2026-12-22T00:45:00Z"
            return super().document(key)

    monkeypatch.setattr(runtime_floor_history, "_brief_of", lambda *_: "")
    queue = Newest(("2026-12-22T00:29:00Z", "A"))
    for loads, expected in ((ONE_LOAD, True), (queue, False)):
        jobs = runtime_floor_history.ended_jobs([_row(0, CLAIM, SPLIT)], loads, 60)
        assert jobs["OMN-9001"][0].needs_split is expected


@pytest.mark.parametrize(
    ("newest", "expected"),
    [
        ("2026-12-22T00:29:00Z", True),
        ("2026-12-22T00:20:00Z", True),
        ("2026-12-22T00:29:30Z", False),
        ("2026-12-22T01:30:00Z", True),
        ("soon", False),
    ],
    ids=["the-kept-one", "older", "text-not-kept", "after-the-job", "no-time"],
)
def test_the_last_load_before_the_start_needs_a_kept_text(
    newest: str, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Newest(_Queue):
        def document(self, key: str) -> str:
            if key.startswith(runtime_floor_history.LOADED_AT_PREFIX):
                return newest
            return super().document(key)

    monkeypatch.setattr(runtime_floor_history, "_brief_of", lambda *_: "")
    queue = Newest(("2026-12-22T00:29:00Z", "A"))
    jobs = runtime_floor_history.ended_jobs([_row(0, CLAIM, SPLIT)], queue, 60)
    assert jobs["OMN-9001"][0].needs_split is expected


@pytest.mark.parametrize(
    ("texts", "expected"),
    [(("A", "B"), False), (("B", "A"), False), (("A", "A"), True), (("",), False)],
    ids=["two-texts", "two-texts-other-order", "the-same-twice", "empty"],
)
def test_the_last_load_has_one_text(texts: tuple[str, ...], expected: bool) -> None:
    queue = _Queue(*(("2026-12-22T00:29:00Z", text) for text in texts))
    jobs = runtime_floor_history.ended_jobs([_row(0, CLAIM, SPLIT)], queue, 60)
    assert jobs["OMN-9001"][0].needs_split is expected


def test_a_load_kept_between_two_reads_changes_no_text() -> None:
    class Changing(_Queue):
        """Each later read of the history also finds a load made while the job ran."""

        reads = 0

        def document(self, key: str) -> str:
            if not key.startswith(runtime_floor_history.READ_PREFIX):
                return ""
            self.reads += 1
            later = [("2026-12-22T00:45:00Z", "B")] if self.reads > 1 else []
            return json.dumps([("2026-12-22T00:29:00Z", "A"), *later])

    lines = [_row(0, CLAIM, SPLIT), _row(4, CLAIM, "run=r1")]
    job = runtime_floor_history.ended_jobs(lines, Changing(), 60)["OMN-9001"][0]
    assert (job.needs_split, job.criteria_fingerprint) == (True, "A")
