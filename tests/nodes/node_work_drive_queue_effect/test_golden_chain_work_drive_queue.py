# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cases of node_work_drive_queue_effect: a due step becomes one queue line, once, only while the switch is on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.work_drive.model_work_drive_steps import (
    ModelWorkDriveStep,
    ModelWorkDriveSteps,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    _line,
)
from omnimarket.nodes.node_work_drive_queue_effect.handlers.handler_work_drive_queue import (
    HandlerWorkDriveQueue,
)
from omnimarket.nodes.node_work_drive_queue_effect.models.model_work_drive_queued import (
    ModelWorkDriveCriteria,
    ModelWorkDriveQueued,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 30, 21, 0, tzinfo=UTC)
HEAD = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


def queue(clock: list[datetime] | None = None) -> HandlerFloorFillWorkQueue:
    held = clock or [NOW]
    return HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: held[0], lease_ttl_seconds=600
    )


def step(number: int = 7, **changes: Any) -> ModelWorkDriveStep:
    values: dict[str, Any] = {
        "repository": "example-org/alpha",
        "number": number,
        "head": HEAD,
        "reason": "reader_due",
        "owner": "reader",
        "due": True,
        "obligation_id": f"key-{number}",
        "since": "2026-12-30T20:22:40Z",
        "writer": "build-one",
        "ticket": "OMN-7",
    }
    values.update(changes)
    return ModelWorkDriveStep(**values)


def steps(
    *changes: ModelWorkDriveStep, placing: bool = True, limit: int = 5
) -> ModelWorkDriveSteps:
    return ModelWorkDriveSteps(
        made_at=NOW,
        window_start=NOW - timedelta(days=2),
        counts={},
        changes=changes,
        placing=placing,
        max_lines_per_pass=limit,
    )


def delivers(labels: tuple[str, ...] = ("AC1",)) -> Any:
    found = (
        ModelWorkDriveCriteria(labels=labels, criteria=("AC1: one line is stored",))
        if labels
        else ModelWorkDriveCriteria(unread="no contract at the head")
    )
    return lambda: lambda _pr, _ticket, _head: found


def place(
    held: HandlerFloorFillWorkQueue,
    request: ModelWorkDriveSteps,
    umbrella: tuple[str, ...] = ("OMN-1",),
    at: datetime = NOW,
) -> ModelWorkDriveQueued:
    return HandlerWorkDriveQueue(
        open_queue=lambda: held,
        umbrella_tickets=lambda: umbrella,
        open_criteria=delivers(),
        clock=lambda: at,
    ).handle(request)


def test_work_drive_places_once_one_line_for_a_due_reader() -> None:
    held = queue()
    result = place(held, steps(step()))
    (line,) = result.stored
    assert line.lane == "reading2-alpha-7-a1b2c3d4-v"
    assert held.documents()[line.lane].split("\t")[:5] == [
        line.lane,
        "OMN-7",
        "alpha",
        "lab",
        "alpha#7",
    ]
    assert list(held.pending()) == [line.lane]


def test_work_drive_places_once_the_same_key_gives_no_second_line() -> None:
    held = queue()
    place(held, steps(step()))
    again = place(held, steps(step()))
    assert (again.stored, again.skipped) == ((), {"already_stored": 1})
    assert len(held.documents()) == 1


class BlindQueue(HandlerFloorFillWorkQueue):
    """A queue whose reads show nothing, as two passes see it before either has written."""

    blind = True

    def documents(self) -> dict[str, str]:
        return {} if self.blind else super().documents()

    def rows(self) -> dict[str, Any]:
        return {} if self.blind else super().rows()


def test_work_drive_places_once_two_passes_at_the_same_moment() -> None:
    store = InMemoryFloorStateStore()
    first, second = (
        BlindQueue(store=store, now=lambda: NOW, lease_ttl_seconds=600)
        for _ in range(2)
    )
    place(first, steps(step()))
    place(second, steps(step()))
    first.blind = False
    assert list(first.pending()) == ["reading2-alpha-7-a1b2c3d4-v"]


def test_work_drive_places_once_a_reader_takes_the_name_the_lane_queue_uses() -> None:
    theirs = _line("alpha#7", HEAD, "OMN-7", ("AC1",), "2026-12-30T21:00:00Z", "lab")
    (ours,) = place(queue(), steps(step())).stored
    assert ours.lane == theirs.lane


def test_work_drive_places_once_nothing_is_stored_with_the_switch_off() -> None:
    def never() -> HandlerFloorFillWorkQueue:
        raise AssertionError("the queue was opened with the switch off")

    result = HandlerWorkDriveQueue(
        open_queue=never, umbrella_tickets=lambda: (), clock=lambda: NOW
    ).handle(steps(step(), placing=False))
    assert (result.stored, result.skipped) == ((), {"switch_off": 1})


@pytest.mark.parametrize(
    ("reason", "name"),
    [("refused", "Problem: a second reader refused"), ("check_red", "lint")],
)
def test_work_drive_places_once_a_writer_line_passes_the_queue_intake(
    reason: str, name: str
) -> None:
    held = queue()
    writer = step(reason=reason, owner="writer", red_contexts=("lint",))
    (line,) = place(held, steps(writer)).stored
    assert line.lane == "writer2-alpha-7-a1b2c3d4"
    assert name in held.documents()[line.lane]


def test_work_drive_places_once_a_change_already_waiting_gets_no_second_line() -> None:
    held = queue()
    held.enqueue_documents(
        {"other": "other\tOMN-9\talpha\tlab\talpha#7\tbrief\tsonnet"}
    )
    result = place(held, steps(step()))
    assert (result.stored, result.skipped) == ((), {"change_already_queued": 1})


def test_work_drive_places_once_the_pass_limit_holds() -> None:
    held = queue()
    result = place(held, steps(step(7), step(8), limit=1))
    assert [s.number for s in result.stored] == [7]
    assert result.skipped == {"pass_limit": 1}


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"ticket": None}, "no_ticket"),
        ({"ticket": "OMN-1"}, "umbrella_ticket"),
        ({"owner": "writer", "reason": "refused", "refusals": 2}, "refused_twice"),
        (
            {"due": False, "owner": "orchestrator", "reason": "writer_blocked"},
            "writer_blocked",
        ),
        ({"due": False, "reason": "reading_unclear"}, "reading_unclear"),
    ],
)
def test_work_drive_places_once_what_no_rule_places_is_an_exception(
    changes: dict[str, Any], reason: str
) -> None:
    held = queue()
    result = place(held, steps(step(**changes)))
    assert result.stored == ()
    assert [e.reason for e in result.exceptions] == [reason]
    assert held.documents() == {}


def test_work_drive_places_once_a_change_no_row_names_is_never_placed() -> None:
    result = place(queue(), steps(step(named_in_rows=False)))
    assert (result.stored, result.exceptions) == ((), ())


def test_work_drive_places_once_a_closed_line_still_due_is_raised() -> None:
    held = queue()
    (line,) = place(held, steps(step())).stored
    assert held.lease(line.lane, "placer")
    assert held.complete(line.lane, "placer")
    soon = place(held, steps(step()), at=NOW + timedelta(minutes=5))
    late = place(held, steps(step()), at=NOW + timedelta(hours=2))
    assert (soon.exceptions, soon.stored) == ((), ())
    assert [e.reason for e in late.exceptions] == ["ended_without_result"]


def test_work_drive_unread_is_named_unread_queue_stores_nothing() -> None:
    def broken() -> HandlerFloorFillWorkQueue:
        raise ValueError("store-dsn-unset")

    result = HandlerWorkDriveQueue(
        open_queue=broken, umbrella_tickets=lambda: (), clock=lambda: NOW
    ).handle(steps(step()))
    assert (result.stored, result.unread) == ((), "unread: ValueError")


def test_work_drive_places_once_no_delivered_criterion_is_an_exception() -> None:
    held = queue()
    result = HandlerWorkDriveQueue(
        open_queue=lambda: held,
        umbrella_tickets=lambda: (),
        open_criteria=delivers(()),
        clock=lambda: NOW,
    ).handle(steps(step()))
    assert [e.reason for e in result.exceptions] == ["no_delivered_criterion"]
    assert held.documents() == {}
