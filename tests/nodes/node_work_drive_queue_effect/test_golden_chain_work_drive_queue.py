# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cases of node_work_drive_queue_effect: a due step becomes one queue line, once, only while the switch is on."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLineRefusal,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    _line,
)
from omnimarket.nodes.node_work_drive_queue_effect.handlers import (
    handler_work_drive_queue,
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


@pytest.mark.parametrize("closed_as", ["done", "refused"])
def test_work_drive_places_once_a_closed_line_is_not_waiting(closed_as: str) -> None:
    held = queue()
    (first,) = place(held, steps(step())).stored
    assert held.lease(first.lane, "placer")
    if closed_as == "done":
        assert held.complete(first.lane, "placer")
    else:
        assert held.refuse(first.lane, "placer", "no host")
    result = place(held, steps(step(head="b" * 40)))
    assert [line.head for line in result.stored] == ["b" * 40]
    assert result.skipped == {}


def test_work_drive_places_once_a_refused_line_still_due_is_raised_at_once() -> None:
    held = queue()
    (line,) = place(held, steps(step())).stored
    assert held.lease(line.lane, "placer")
    assert held.refuse(line.lane, "placer", "no host")
    result = place(held, steps(step()))
    assert result.stored == ()
    assert [e.reason for e in result.exceptions] == ["ended_without_result"]


def test_work_drive_places_once_a_line_the_intake_refuses_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = ModelLineRefusal(lane="lane", ticket="OMN-7", reason="no Read at line")
    monkeypatch.setattr(
        handler_work_drive_queue,
        "SPLIT_LINES",
        lambda _text, **_kwargs: ({}, (refusal,)),
    )
    held = queue()
    result = place(held, steps(step()))
    assert result.stored == ()
    assert [(e.reason, e.detail) for e in result.exceptions] == [
        ("intake_refused", "no Read at line")
    ]
    assert held.documents() == {}


def test_work_drive_places_once_two_due_steps_of_one_change_give_one_line() -> None:
    held = queue()
    result = place(held, steps(step(), step(head="b" * 40)))
    assert [line.head for line in result.stored] == [HEAD]
    assert result.skipped == {"change_already_queued": 1}


@pytest.mark.parametrize("missing", [{"head": None}, {"obligation_id": None}])
def test_work_drive_places_once_a_due_step_with_no_head_is_raised(
    missing: dict[str, Any],
) -> None:
    held = queue()
    result = place(held, steps(step(**missing)))
    assert result.stored == ()
    assert [e.reason for e in result.exceptions] == ["no_head"]
    assert held.documents() == {}


def test_work_drive_places_once_refusals_do_not_stop_a_reader() -> None:
    (line,) = place(queue(), steps(step(refusals=5))).stored
    assert line.lane.startswith("reading2-")


class ReopenedQueue(HandlerFloorFillWorkQueue):
    """A queue whose line was placed once and is waiting again."""

    def rows(self) -> dict[str, Any]:
        return {
            lane: {"state": "held", "placed_at": NOW.isoformat()}
            for lane in self.documents()
        }


def test_work_drive_places_once_a_line_waiting_again_is_not_ended() -> None:
    held = ReopenedQueue(
        store=InMemoryFloorStateStore(), now=lambda: NOW, lease_ttl_seconds=600
    )
    place(held, steps(step()))
    late = place(held, steps(step()), at=NOW + timedelta(hours=2))
    assert (late.exceptions, late.skipped) == ((), {"already_stored": 1})


CONTRACT_TEXT = """\
requirements:
  - acceptance:
      - id: ac1
        statement: one line is stored
      - id: AC2
        statement: a second line is not stored
"""


def criteria_clone(root: Path, text: str) -> str:
    """A clone of repository alpha under ``root`` holding the ticket contract; the head it was committed at."""
    clone = root / "alpha"
    (clone / "contracts").mkdir(parents=True)
    (clone / "contracts" / "OMN-7.yaml").write_text(text, encoding="utf-8")
    git = [
        "git",
        "-C",
        str(clone),
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
    ]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "contracts"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "contract"], check=True)
    shown = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    )
    return shown.stdout.strip()


def read_at_head(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    named: ModelWorkDriveCriteria,
    head: str,
) -> ModelWorkDriveCriteria:
    monkeypatch.setattr(
        handler_work_drive_queue,
        "HEAD_DELIVERS_SOURCE",
        lambda *_args: lambda _pr, _ticket: named,
    )
    read = handler_work_drive_queue._criteria_reader({"OMNI_HOME": str(root)})
    return read("alpha#7", "OMN-7", head)


@pytest.mark.parametrize(
    ("labels", "found"),
    [
        (("AC1",), ("one line is stored",)),
        (("AC2", "AC1"), ("a second line is not stored", "one line is stored")),
    ],
)
def test_work_drive_places_once_only_the_delivered_criteria_are_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    labels: tuple[str, ...],
    found: tuple[str, ...],
) -> None:
    head = criteria_clone(tmp_path, CONTRACT_TEXT)
    named = ModelWorkDriveCriteria(labels=labels)
    result = read_at_head(monkeypatch, tmp_path, named, head)
    assert (result.labels, result.criteria) == (labels, found)


@pytest.mark.parametrize(
    ("text", "labels", "head", "unread"),
    [
        (CONTRACT_TEXT, ("AC9",), None, "the contract states no criterion"),
        (CONTRACT_TEXT, ("AC1",), "f" * 40, "contract CalledProcessError"),
        ("- a list\n", ("AC1",), None, "contract AttributeError"),
        (CONTRACT_TEXT, (), None, "no contract at the head"),
    ],
)
def test_work_drive_unread_is_named_contract_that_names_no_criterion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    text: str,
    labels: tuple[str, ...],
    head: str | None,
    unread: str,
) -> None:
    committed = criteria_clone(tmp_path, text)
    named = ModelWorkDriveCriteria(
        labels=labels, unread="" if labels else "no contract at the head"
    )
    result = read_at_head(monkeypatch, tmp_path, named, head or committed)
    assert (result.labels, result.unread) == ((), unread)


def test_work_drive_places_once_jobs_alive_are_held_to_the_limit() -> None:
    request = steps(step(7), step(8), step(9)).model_copy(
        update={"max_jobs_alive": 3, "live_job_lanes": ("reading2-alpha-1-abc-v",)}
    )
    answered = place(queue(), request)
    assert [line.number for line in answered.stored] == [7, 8]
    assert answered.skipped == {"alive_limit": 1}


def test_work_drive_places_once_a_waiting_line_counts_as_a_job_alive() -> None:
    held = queue()
    limit = {"max_jobs_alive": 1}
    first = place(held, steps(step(7)).model_copy(update=limit))
    again = place(held, steps(step(8)).model_copy(update=limit))
    assert [line.number for line in first.stored] == [7]
    assert again.stored == ()
    assert again.skipped == {"alive_limit": 1}


def test_work_drive_places_once_a_jobs_alive_limit_of_zero_stores_nothing() -> None:
    held = queue()
    result = place(held, steps(step()).model_copy(update={"max_jobs_alive": 0}))
    assert result.stored == ()
    assert result.skipped == {"alive_limit": 1}
    assert held.documents() == {}


@pytest.mark.parametrize("closed_as", ["done", "refused"])
def test_work_drive_places_once_a_closed_line_is_not_a_job_alive(
    closed_as: str,
) -> None:
    held = queue()
    (first,) = place(held, steps(step(7))).stored
    assert held.lease(first.lane, "placer")
    if closed_as == "done":
        assert held.complete(first.lane, "placer")
    else:
        assert held.refuse(first.lane, "placer", "no host")
    result = place(held, steps(step(8)).model_copy(update={"max_jobs_alive": 1}))
    assert [line.number for line in result.stored] == [8]
    assert result.skipped == {}
