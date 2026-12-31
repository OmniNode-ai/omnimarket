# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Free places at selection and completed readings before a queue lease."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.remote_lane_placement import (
    ModelRemoteLaneHostReading,
    ModelRemoteLanePlacementRequest,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    END_MARK,
    STATE_REFUSED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    lane_queue,
    owed_second_reader_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_fill_lane_plan import (
    HandlerFillLanePlan,
)
from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
    HandlerRemoteLanePlacement,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    BOUNDS,
    T0,
    _ledger_row,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_lane_lease_omn24049 import (
    _CALLERS,
    _SECOND,
    _line,
    _queue,
    _SentBy,
)

pytestmark = pytest.mark.unit
_PR = "omnimarket#7"
_HEAD = "a" * 40


@pytest.mark.parametrize(
    ("slots", "placed", "other_slots", "expected"),
    [
        (0, 4, 3, "small"),  # full despite spare cores
        (3, 4, 1, "small"),  # the launcher took the last place since the probe
        (3, 3, 2, "small"),  # only one of the three advertised places remains
        (1, 1, 3, "small"),  # the probe itself limits available places
        (2, 2, 2, "large"),  # spare cores break a tie
        (0, 4, 0, None),
    ],
)
def test_placement_picks_free_place(
    slots: int, placed: int, other_slots: int, expected: str | None
) -> None:
    large = ModelRemoteLaneHostReading(
        name="large", lane_slots=slots, lane_cap=4, placed=placed, rank_free=20
    )
    small = ModelRemoteLaneHostReading(
        name="small",
        lane_slots=other_slots,
        lane_cap=4,
        placed=4 - other_slots,
        rank_free=2,
    )
    for readings in ((large, small), (small, large)):
        answer = HandlerRemoteLanePlacement().handle(
            ModelRemoteLanePlacementRequest(engine="codex", readings=readings)
        )
        assert answer.host == expected
        if expected is None:
            assert {v.reason for v in answer.verdicts} == {"no-lane-slot"}


def _reading(lane: str, head: str, pr: str = _PR) -> str:
    brief = _SECOND.format(n=lane, pr=pr) + f"\\nhead={head}"
    return _line(lane, brief, pr)


@_CALLERS
def test_finished_reading_ends_line_before_lease(
    tmp_path: Path,
    sent_by: _SentBy,
    now: datetime | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at = now or datetime.now(UTC)
    rows = [
        _ledger_row(
            "TERMINAL",
            "another-name",
            at - timedelta(minutes=2),
            f"outcome=done | pr=OmniNode-ai/{_PR} | head={_HEAD}",
            "Second reading: ACCEPTED",
        )
    ]
    leased: list[str] = []
    lease = HandlerFloorFillWorkQueue.lease

    def record(queue: HandlerFloorFillWorkQueue, item: str, placer: str) -> bool:
        leased.append(item)
        return lease(queue, item, placer)

    def unexpected_capacity_read(self: HandlerFillLanePlan, document: str) -> str:
        pytest.fail("a completed reading must end before reserving a test place")

    monkeypatch.setattr(HandlerFloorFillWorkQueue, "lease", record)
    monkeypatch.setattr(HandlerFillLanePlan, "_held_reason", unexpected_capacity_read)
    generated = owed_second_reader_lines._line(
        _PR, _HEAD, "OMN-1", ["AC1"], at.isoformat(), "lab"
    )
    # Supply the ticket quote the intake check needs for a code line.
    quoted = generated.raw.replace(
        "proves: AC1",
        "ticket-criteria: OMN-1\\n> AC1: isolated: reads the change -- falsifier: uv run pytest tests/test_reader.py -q\\nproves: AC1",
    )
    text = (
        _reading("q-same", _HEAD)
        + quoted
        + "\n"
        + _reading("q-new", "b" * 40)
        + _reading("q-other", _HEAD, "omnimarket#8")
    )
    sent = sent_by(tmp_path, text, rows, (), at)
    assert sent == {"q-new", "q-other"}
    assert set(leased) == {"q-new", "q-other"}


@_CALLERS
@pytest.mark.parametrize(
    ("outcome", "text"),
    [
        ("done", "Draft wants a second reader from another lane"),
        ("partial", "Second reading: still running"),
        ("blocked", "Second reader: could not run the checks"),
        ("done", "Second reading could not be done: no test place"),
        ("done", "Second reading: no free place, nothing done"),
        ("done", "Refused: the commit hook refused my repair, nothing pushed"),
        ("done", "Second reading ended"),
    ],
)
def test_finished_reading_ends_line_only_on_completion(
    tmp_path: Path, sent_by: _SentBy, now: datetime | None, outcome: str, text: str
) -> None:
    at = now or datetime.now(UTC)
    rows = [
        _ledger_row(
            "TERMINAL",
            "another-name",
            at - timedelta(minutes=2),
            f"outcome={outcome} | pr={_PR} | head={_HEAD}",
            text,
        )
    ]
    sent = sent_by(tmp_path, _reading("q-next", _HEAD), rows, (), at)
    assert sent == {"q-next"}


@_CALLERS
@pytest.mark.parametrize(
    ("text", "kind", "again"),
    [
        ("Second reading could not be done: no test place", "", True),
        ("Second reading: no free place, nothing done", "", True),
        ("Second reading not done: the runner was full", "\\nkind: analysis", True),
        ("Second reading: REFUSED at this head", "", False),
        ("Draft pushed once, wants the ready list", "", False),
    ],
)
def test_finished_reading_ends_line_but_an_unread_reader_is_started_again(
    tmp_path: Path,
    sent_by: _SentBy,
    now: datetime | None,
    text: str,
    kind: str,
    again: bool,
) -> None:
    at = now or datetime.now(UTC)
    rows = [
        _ledger_row(
            "CLAIM",
            "q-reader",
            at - timedelta(minutes=4),
            "ticket=OMN-1 | host=h1 | run=r1",
        ),
        _ledger_row(
            "TERMINAL",
            "q-reader",
            at - timedelta(minutes=2),
            f"outcome=done | pr={_PR} | head={_HEAD}",
            text,
        ),
    ]
    line = _reading("q-reader", _HEAD + kind)
    sent = sent_by(tmp_path, line, rows, {"q-reader"}, at)
    assert sent == ({"q-reader"} if again else set())


def test_placement_picks_free_place_even_with_a_pin() -> None:
    answer = HandlerRemoteLanePlacement().handle(
        ModelRemoteLanePlacementRequest(
            engine="codex",
            pinned_host="full",
            readings=(
                ModelRemoteLaneHostReading(
                    name="full", lane_slots=2, lane_cap=2, placed=2
                ),
                ModelRemoteLaneHostReading(name="free", lane_slots=2, lane_cap=2),
            ),
        )
    )
    assert answer.host is None
    assert {v.host: v.reason for v in answer.verdicts} == {
        "full": "no-lane-slot",
        "free": "not-pinned",
    }


@pytest.mark.parametrize("holder", [None, "run-1", "peer"])
def test_finished_reading_ends_line_once_and_respects_other_leases(
    holder: str | None,
) -> None:
    queue = _queue(_reading("q-reader", _HEAD))
    if holder:
        held = queue.lease("q-reader", holder)
        assert held

    def plan() -> lane_queue.ModelLaneQueuePlan:
        return lane_queue.plan_tick(
            queue,
            placer="run-1",
            room=0,
            claimed=(),
            now=T0,
            bounds=BOUNDS,
            finished_readings={(_PR, _HEAD)},
            places=HandlerQueuePlaces(),
        )

    first = plan()
    assert first.take == ()
    row = queue.row("q-reader")
    assert row is not None
    if holder == "peer":
        assert first.already_read == ()
        assert queue.live_holder(row) == "peer"
        return
    assert first.already_read == ("q-reader",)
    assert first.pending == 0
    assert row["state"] == STATE_REFUSED
    assert row["reason"] == f"reading-finished: {_PR} at {_HEAD}"
    second = plan()
    assert second.already_read == ()
    assert queue.pending() == ()


def test_finished_reading_ends_line_only_for_an_unambiguous_reader() -> None:
    places = HandlerQueuePlaces()
    finished = {(_PR, _HEAD)}
    cells = {"outcome": "done", "pr": _PR, "head": _HEAD.upper(), "verdict": "refused"}
    assert places.finished_reading(cells, "") == (_PR, _HEAD)
    assert places.finished_reading({**cells, "head": _HEAD[:8]}, "") is None
    writer = {"outcome": "done", "pr": _PR, "head": _HEAD}
    for result in ("Second read done: REFUSED", "Second reader: AC1 PROVEN"):
        assert places.finished_reading(writer, result) == (_PR, _HEAD)
    for request in ("Second reader requested", "Second reading pending"):
        assert places.finished_reading(writer, request) is None
    brief = f"second-lane-pr={_PR}\\nhead={_HEAD}"
    for other in (
        f"continue the change\\nhead={_HEAD}",
        f"second-lane-pr={_PR}\\n> head={_HEAD}",
        f"second-lane-pr={_PR}\\n~~~\\nhead={_HEAD}\\n~~~",
        brief + "\\nhead=" + "b" * 40,
        brief + "\\ncontinues-pr=omnimarket#8",
    ):
        assert (
            places.finished_reading_reason(_line("q", other, _PR), finished, END_MARK)
            is None
        )
    assert places.finished_reading_reason(_line("q", brief, _PR), finished, END_MARK)
