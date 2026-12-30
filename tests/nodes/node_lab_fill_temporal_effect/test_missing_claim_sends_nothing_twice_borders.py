# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: the borders of a sent line, each through the plan and launch of a pass.

A row at the very instant of the send, the two waiting times, and a write that still names an earlier send.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from tests.nodes.node_lab_fill_temporal_effect import plan_step as lane_queue
from tests.nodes.node_lab_fill_temporal_effect import (
    test_missing_claim_sends_nothing_twice as shared,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    PLACED,
    _Lab,
    _row,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_late_pass import (
    _sent_once,
    _snapshot,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_repairs import (
    _at,
)

pytestmark = pytest.mark.unit

_BEFORE_AT_AFTER = pytest.mark.parametrize(
    "offset", [-1, 0, 1], ids=["just-before", "at-the-send", "just-after"]
)


def _sent(answer: tuple[int, str] | None = PLACED) -> _Lab:
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    return lab


def _read_late(lab: _Lab) -> dict[str, Any]:
    lab.at(1200).read("run-2")
    return lab.row()


@_BEFORE_AT_AFTER
def test_missing_claim_sends_nothing_twice_and_a_claim_counts_only_after_the_send(
    offset: int,
) -> None:
    lab = _sent()
    lab.ledger = [_row("CLAIM", "q-a", _at(offset))]
    row = _read_late(lab)
    assert (row["start"] == "started") is (offset > 0)
    assert bool(row.get("held_reason")) is (offset <= 0)


@_BEFORE_AT_AFTER
def test_missing_claim_sends_nothing_twice_and_a_failed_start_counts_only_after_the_send(
    offset: int,
) -> None:
    lab = _sent()
    lab.ledger = [_row("STATUS", "q-a", _at(offset), " | status=no-host | exit=75")]
    row = _read_late(lab)
    assert len(lab.sent) == (2 if offset > 0 else 1)
    assert bool(row.get("held_reason")) is (offset <= 0)


@_BEFORE_AT_AFTER
def test_missing_claim_sends_nothing_twice_and_an_end_counts_only_after_the_send(
    offset: int,
) -> None:
    lab = _sent()
    lab.ledger = [_row("TERMINAL", "q-a", _at(offset), " | outcome=done")]
    assert (_read_late(lab)["start"] == "started") is (offset > 0)


@_BEFORE_AT_AFTER
def test_missing_claim_sends_nothing_twice_and_a_run_claimed_at_the_send_is_not_this_sends(
    offset: int,
) -> None:
    lab = _sent()
    lab.ledger = [
        _row("CLAIM", "q-a", _at(offset), " | run=r1"),
        _row("TERMINAL", "q-a", _at(60), " | run=r1 | outcome=done"),
    ]
    assert (_read_late(lab)["start"] == "started") is (offset > 0)


@_BEFORE_AT_AFTER
def test_missing_claim_sends_nothing_twice_and_ends_at_the_send_conflict_nothing(
    offset: int,
) -> None:
    lab = _sent()
    lab.ledger = [
        _row("TERMINAL", "q-a", _at(offset), " | outcome=done"),
        _row(
            "TERMINAL",
            "q-a",
            _at(offset),
            " | outcome=unknown | ended status=crashed exit=1",
        ),
    ]
    row = _read_late(lab)
    expected = lane_queue.CONFLICT_REASON if offset > 0 else lane_queue.HELD_REASON
    assert row["held_reason"] == expected


def test_missing_claim_sends_nothing_twice_and_an_owed_row_is_dated_from_its_store() -> (
    None
):
    lab = _sent()
    _read_late(lab)
    assert lab.owed[0].startswith("2026-12-14T20:20:00Z | STATUS | lane=q-a | ")
    assert " | since=2026-12-14T20:00:00Z | " in lab.owed[0]


@pytest.mark.parametrize(
    "waited", [899, 900, 901], ids=["just-before", "at-the-limit", "just-after"]
)
def test_missing_claim_sends_nothing_twice_and_a_finished_send_waits_through_the_grace_time(
    waited: int,
) -> None:
    lab = _sent()
    lab.at(waited).read("run-2")
    assert lab.row()["state"] == "done"
    assert bool(lab.row().get("held_reason")) is (waited > 900)
    assert len(lab.owed) == (1 if waited > 900 else 0)
    assert lab.sent == ["q-a"]


@pytest.mark.parametrize(
    "waited", [899, 900, 901], ids=["just-before", "at-the-limit", "just-after"]
)
def test_missing_claim_sends_nothing_twice_and_an_unsettled_send_waits_up_to_the_settle_time(
    waited: int,
) -> None:
    lab = _sent(None)
    lab.at(waited).read("run-2")
    assert bool(lab.row().get("held_reason")) is (waited >= 900)
    assert len(lab.owed) == (1 if waited >= 900 else 0)
    assert lab.sent == ["q-a"]


@pytest.mark.parametrize(
    "waited", [899, 900, 901], ids=["just-before", "at-the-limit", "just-after"]
)
def test_missing_claim_sends_nothing_twice_and_a_started_line_keeps_its_ticket_through_the_grace_time(
    waited: int,
) -> None:
    lab = _Lab(("q-a", 1), ("q-b", 1))
    lab.run("run-1", 2)
    assert lab.queue.settle_start("q-a", 1, "started")
    lab.at(waited).run("run-2", 2)
    assert lab.sent == (["q-a", "q-b"] if waited > 900 else ["q-a"])


@pytest.mark.parametrize("waited", [700, 901], ids=["between-the-two", "after-both"])
@pytest.mark.parametrize("road", ["finished", "unsettled"])
def test_missing_claim_sends_nothing_twice_and_each_road_waits_on_its_own_time(
    monkeypatch: pytest.MonkeyPatch, road: str, waited: int
) -> None:
    """The two waiting times are given different values, so that neither can stand in for the other."""
    monkeypatch.setattr(
        shared, "BOUNDS", shared.BOUNDS.model_copy(update={"claim_grace_seconds": 600})
    )
    lab = _sent(PLACED if road == "finished" else None)
    lab.at(waited).read("run-2")
    passed = waited > (600 if road == "finished" else 900)
    assert bool(lab.row().get("held_reason")) is passed


# A write that names an earlier send, at every function that takes the number of a send.
def _second_send(first: str) -> _Lab:
    """Send 2 is open; send 1 was disposed of by a pass, or put back by its own holder."""
    lab = _sent(None)
    queue = lab.queue
    if first == "disposed":
        lab.at(700)
        assert queue.dispose("q-a", 1, state="released", reason="x")
    else:
        assert queue.release("q-a", "run-1", "x")
    assert queue.lease("q-a", "run-2")
    assert queue.mark_started("q-a", "run-2")
    lab.at(1400)
    return lab


_WRITERS: dict[str, Callable[[HandlerFloorFillWorkQueue, int], bool]] = {
    "dispose": lambda queue, send: queue.dispose(
        "q-a", send, state="released", reason="y", restarts=1
    ),
    "repair_document": lambda queue, send: queue.repair_document(
        "q-a", send, f"{queue.document('q-a')} repaired"
    ),
    "settle_start": lambda queue, send: queue.settle_start("q-a", send, "failed"),
    "hold": lambda queue, send: queue.hold("q-a", send, "z"),
    "lease": lambda queue, send: queue.lease("q-a", "run-3", send_no=send),
}


@pytest.mark.parametrize("first", ["disposed", "put-back"])
@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_missing_claim_sends_nothing_twice_and_no_writer_takes_an_earlier_send(
    writer: str, first: str
) -> None:
    lab = _second_send(first)
    before = _snapshot(lab)
    assert _WRITERS[writer](lab.queue, 1) is False
    assert _snapshot(lab) == before
    # The same write of the send the line is at goes through.
    assert _WRITERS[writer](lab.queue, 2) is True


@pytest.mark.parametrize("cause", ["crash", "host", "refusal", "claim", "silence"])
@pytest.mark.parametrize("road", ["finished", "unsettled"])
def test_missing_claim_sends_nothing_twice_and_a_pass_overtaken_by_a_later_send_writes_nothing(
    road: str, cause: str
) -> None:
    """Pass A reads send 1; before it writes, pass B disposes of send 1, sends again and dies or ends."""
    second: dict[str, Any] = {"host_state": {"q-a": (_at(90), "no-host")}}
    if cause in ("claim", "silence"):
        lab = _sent(PLACED if road == "finished" else None)
        lab.at(1200)
        first: dict[str, Any] = {}
        if cause == "claim":
            lab.ledger = [_row("CLAIM", "q-a", _at(60))]
    else:
        lab, first = _sent_once(road, cause)
        # A refusal ends the line, so there the later pass reads a host's refusal and sends again.
        if cause != "refusal":
            second = first
    lab.answer = PLACED if road == "finished" else None
    read = lab._reader()
    after_b: list[tuple[dict[str, Any], str]] = []

    def overtaken(sent: Mapping[str, Any]) -> Any:
        found = read(sent)
        lab.run("run-b", **second)
        after_b.append(_snapshot(lab))
        lab.at(3000)
        return found

    lab.run("run-a", send_reader=overtaken, on_transition=lab.owed.append, **first)
    b_row, b_document = after_b[0]
    row, document = _snapshot(lab)
    assert b_row["send_no"] == 2
    assert lab.sent == ["q-a", "q-a"]
    assert json.dumps(row, sort_keys=True) == json.dumps(b_row, sort_keys=True)
    assert document == b_document
