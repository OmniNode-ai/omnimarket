# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cases of node_work_drive_queue_effect: a due step becomes one delegation request, once, only while the switch is on."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_core.enums.enum_delegation_routing_order_refusal import (
    EnumDelegationRoutingOrderRefusal,
)
from omnibase_core.models.delegation.model_delegation_routing_order_answer import (
    ModelDelegationRoutingOrderAnswer,
)

from omnimarket.handlers.chain_scenarios import support
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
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
from omnimarket.nodes.node_work_drive_queue_effect.tests.test_chain_doubles import (
    routed,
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
        last_try_backend_id="example-pin-only-backend",
    )


def delivers(labels: tuple[str, ...] = ("AC1",)) -> Any:
    found = (
        ModelWorkDriveCriteria(labels=labels, criteria=("AC1: one line is stored",))
        if labels
        else ModelWorkDriveCriteria(unread="no contract at the head")
    )
    return lambda: lambda _pr, _ticket, _head: found


def declared(backend_id: str) -> tuple[str, ...] | None:
    """A routing record that declares one pin-only backend."""
    served = ("code_review", "code_generation")
    return served if backend_id == "example-pin-only-backend" else None


class Passed:
    """One pass: its answer and the delegation requests it returned."""

    def __init__(self, out: Any) -> None:
        parts = out if isinstance(out, tuple) else (out,)
        self.result: ModelWorkDriveQueued = parts[-1]
        self.requests: tuple[ModelDelegateSkillRequest, ...] = parts[:-1]
        self.sent = self.result.sent
        self.skipped = self.result.skipped
        self.exceptions = self.result.exceptions
        self.unread = self.result.unread


def place(
    held: HandlerFloorFillWorkQueue,
    request: ModelWorkDriveSteps,
    umbrella: tuple[str, ...] = ("OMN-1",),
    at: datetime = NOW,
    route: Any = routed,
    labels: tuple[str, ...] = ("AC1",),
    backend: Any = None,
) -> Passed:
    return Passed(
        HandlerWorkDriveQueue(
            open_queue=lambda: held,
            umbrella_tickets=lambda: umbrella,
            open_criteria=delivers(labels),
            read_route=route,
            read_backend=backend or declared,
            clock=lambda: at,
        ).handle(request)
    )


def test_work_drive_places_once_one_delegation_request_for_a_due_reader() -> None:
    held = queue()
    result = place(held, steps(step()))
    (job,) = result.sent
    (request,) = result.requests
    assert job.lane == "reading2-alpha-7-a1b2c3d4-v"
    assert (request.task_type, request.correlation_id) == (
        "code_review",
        job.correlation_id,
    )
    assert (request.backend_id, request.model, request.wait) == (None, None, False)
    assert (request.max_tokens, request.requested_timeout_seconds) == (8192, 300)
    assert request.metadata["kind_of_work"] == "second_reading"
    assert request.metadata["change"] == "alpha#7"
    assert request.metadata["head"] == HEAD
    assert request.metadata["done_test"].startswith("A verdict")
    assert request.metadata["limits"] == "max_tokens=8192 timeout_seconds=300"
    for part in ("Kind of work:", "Inputs:", "Done test:", "Limits:", "> AC1:"):
        assert part in request.prompt
    assert held.documents() == {}
    assert list(held.pending()) == []


def test_work_drive_places_once_the_same_job_is_never_sent_again() -> None:
    held = queue()
    first = place(held, steps(step()))
    again = place(held, steps(step()))
    assert (again.requests, again.skipped) == ((), {"already_sent": 1})
    assert len(first.requests) == 1


@pytest.mark.parametrize(
    ("refusal", "reason"),
    [
        (EnumDelegationRoutingOrderRefusal.CHAIN_MISSING, "route_chain_missing"),
        (EnumDelegationRoutingOrderRefusal.OVERLAY_UNBOUND, "route_overlay_unbound"),
    ],
)
def test_work_drive_places_once_a_missing_route_is_a_named_refusal_with_no_worker(
    refusal: EnumDelegationRoutingOrderRefusal, reason: str
) -> None:
    def no_route(task_class: str) -> ModelDelegationRoutingOrderAnswer:
        return ModelDelegationRoutingOrderAnswer(
            ok=False, task_class=task_class, rungs=(), refusal=refusal, detail="none"
        )

    held = queue()
    result = place(held, steps(step()), route=no_route)
    assert (result.requests, result.sent) == ((), ())
    assert [e.reason for e in result.exceptions] == [reason]
    assert (held.documents(), list(held.pending()), held.rows()) == ({}, [], {})
    assert held.row("reading2-alpha-7-a1b2c3d4-v") is None


def test_work_drive_places_once_a_chain_that_does_not_open_on_the_lab_is_a_route() -> (
    None
):
    def harness_first(task_class: str) -> ModelDelegationRoutingOrderAnswer:
        return ModelDelegationRoutingOrderAnswer(
            ok=False,
            task_class=task_class,
            rungs=(),
            refusal=EnumDelegationRoutingOrderRefusal.NOT_LAB_FIRST,
            detail="the chain opens on a harness rung",
        )

    result = place(queue(), steps(step()), route=harness_first)
    assert [r.task_type for r in result.requests] == ["code_review"]


def test_work_drive_places_once_an_unread_route_is_a_named_refusal() -> None:
    def unread(_task_class: str) -> ModelDelegationRoutingOrderAnswer:
        raise ValueError("bus_unavailable")

    held = queue()
    result = place(held, steps(step()), route=unread)
    assert result.requests == ()
    assert [e.reason for e in result.exceptions] == ["route_unread"]
    assert held.documents() == {}


def test_work_drive_places_once_a_reason_with_no_job_kind_is_refused() -> None:
    held = queue()
    result = place(held, steps(step(reason="something_new")))
    assert result.requests == ()
    assert [e.reason for e in result.exceptions] == ["no_job_kind"]


def test_work_drive_places_once_a_send_is_never_seen_by_a_placer() -> None:
    held = queue()
    place(held, steps(step()))
    assert (held.rows(), list(held.pending())) == ({}, [])


class BlindQueue(HandlerFloorFillWorkQueue):
    """A queue whose record reads show nothing, as two passes see it before either has written."""

    def row(self, item: str) -> dict[str, Any] | None:
        return None


def test_work_drive_places_once_two_passes_at_the_same_moment() -> None:
    store = InMemoryFloorStateStore()
    first, second = (
        BlindQueue(store=store, now=lambda: NOW, lease_ttl_seconds=600)
        for _ in range(2)
    )
    one = place(first, steps(step()))
    two = place(second, steps(step()))
    assert (len(one.requests), len(two.requests)) == (1, 0)


def test_work_drive_places_once_a_reader_takes_the_name_the_lane_queue_uses() -> None:
    theirs = _line("alpha#7", HEAD, "OMN-7", ("AC1",), "2026-12-30T21:00:00Z", "lab")
    (ours,) = place(queue(), steps(step())).sent
    assert ours.lane == theirs.lane


def test_work_drive_places_once_nothing_is_sent_with_the_switch_off() -> None:
    def never() -> HandlerFloorFillWorkQueue:
        raise AssertionError("the queue was opened with the switch off")

    result = HandlerWorkDriveQueue(
        open_queue=never, umbrella_tickets=lambda: (), clock=lambda: NOW
    ).handle(steps(step(), placing=False))
    assert isinstance(result, ModelWorkDriveQueued)
    assert (result.sent, result.skipped) == ((), {"switch_off": 1})


@pytest.mark.parametrize(
    ("reason", "kind", "text"),
    [
        ("refused", "repair_after_refusal", "A second reader refused"),
        ("check_red", "repair_red_check", "Failing: lint"),
    ],
)
def test_work_drive_places_once_a_writer_job_is_a_code_request(
    reason: str, kind: str, text: str
) -> None:
    writer = step(reason=reason, owner="writer", red_contexts=("lint",))
    result = place(queue(), steps(writer))
    (request,) = result.requests
    assert result.sent[0].lane == "writer2-alpha-7-a1b2c3d4"
    assert (request.task_type, request.metadata["kind_of_work"]) == (
        "code_generation",
        kind,
    )
    assert text in request.prompt


def test_work_drive_places_once_a_change_already_waiting_gets_no_request() -> None:
    held = queue()
    held.enqueue_documents(
        {"other": "other\tOMN-9\talpha\tlab\talpha#7\tbrief\tsonnet"}
    )
    result = place(held, steps(step()))
    assert (result.requests, result.skipped) == ((), {"change_already_queued": 1})


def test_work_drive_places_once_the_pass_limit_holds() -> None:
    held = queue()
    result = place(held, steps(step(7), step(8), limit=1))
    assert [s.number for s in result.sent] == [7]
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
    assert result.requests == ()
    assert [e.reason for e in result.exceptions] == [reason]
    assert held.documents() == {}


def test_work_drive_places_once_a_change_no_row_names_is_never_placed() -> None:
    result = place(queue(), steps(step(named_in_rows=False)))
    assert (result.requests, result.exceptions) == ((), ())


def hours(count: int) -> datetime:
    return NOW + timedelta(hours=count)


def test_work_drive_places_once_only_the_last_of_three_tries_pins_the_backend() -> None:
    clock = [NOW]
    held = queue(clock)
    tries: list[ModelDelegateSkillRequest] = []
    for hour in (0, 2, 4):
        clock[0] = hours(hour)
        (request,) = place(held, steps(step()), at=clock[0]).requests
        tries.append(request)
    assert [r.backend_id for r in tries] == [None, None, "example-pin-only-backend"]
    assert [r.metadata["attempt"] for r in tries] == ["1", "2", "3"]
    assert [r.metadata["last_rung"] for r in tries] == ["false", "false", "true"]
    assert len({r.correlation_id for r in tries}) == 3
    done = place(held, steps(step()), at=hours(6))
    assert done.requests == ()
    assert [e.reason for e in done.exceptions] == ["ended_without_result"]


def test_work_drive_places_once_a_try_still_in_its_bound_is_not_repeated() -> None:
    held = queue()
    place(held, steps(step()))
    soon = place(held, steps(step()), at=NOW + timedelta(minutes=5))
    assert (soon.exceptions, soon.requests) == ((), ())


@pytest.mark.parametrize(
    ("name", "reason"),
    [("harness-unknown", "route_pin_unresolved"), ("", "no_last_try_route")],
)
def test_work_drive_places_once_an_unresolved_last_try_backend_is_a_named_refusal(
    name: str, reason: str
) -> None:
    clock = [NOW]
    held = queue(clock)
    for hour in (0, 2):
        clock[0] = hours(hour)
        place(held, steps(step()), at=clock[0])
    clock[0] = hours(4)
    named = steps(step()).model_copy(update={"last_try_backend_id": name})
    result = place(held, named, at=clock[0])
    assert result.requests == ()
    assert [e.reason for e in result.exceptions] == [reason]
    assert held.row("reading2-alpha-7-a1b2c3d4-v#3") is None


def last_try_due(backend: Any) -> tuple[HandlerFloorFillWorkQueue, Passed]:
    """The third pass of one job, its first two tries sent and ended."""
    clock = [NOW]
    held = queue(clock)
    for hour in (0, 2):
        clock[0] = hours(hour)
        place(held, steps(step()), at=clock[0])
    clock[0] = hours(4)
    return held, place(held, steps(step()), at=clock[0], backend=backend)


def test_work_drive_places_once_an_unread_backend_record_is_a_named_refusal() -> None:
    def unread(_backend_id: str) -> tuple[str, ...]:
        raise ValueError("record_unread")

    held, result = last_try_due(unread)
    assert (result.requests, result.sent) == ((), ())
    assert [e.reason for e in result.exceptions] == ["route_unread"]
    assert held.row("reading2-alpha-7-a1b2c3d4-v#3") is None


def test_work_drive_places_once_a_backend_of_another_class_is_refused() -> None:
    def writes_code_only(_backend_id: str) -> tuple[str, ...]:
        return ("code_generation",)

    held, result = last_try_due(writes_code_only)
    assert (result.requests, result.sent) == ((), ())
    assert [e.reason for e in result.exceptions] == ["route_pin_unresolved"]
    assert held.row("reading2-alpha-7-a1b2c3d4-v#3") is None


@pytest.mark.parametrize(
    ("name", "pinned", "reasons"),
    [
        ("example-declared-backend", ["example-declared-backend"], []),
        ("example-unknown-backend", [], ["route_pin_unresolved"]),
    ],
)
def test_work_drive_places_once_the_default_reader_knows_declared_backends_only(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    pinned: list[str],
    reasons: list[str],
) -> None:
    served = SimpleNamespace(capabilities=("code_review",))
    record = SimpleNamespace(backend_by_id=lambda: {"example-declared-backend": served})
    monkeypatch.setattr(
        handler_work_drive_queue.routing_tiers_path,
        "load_delegation_routing_overlay",
        lambda: record,
    )
    clock = [NOW]
    held = queue(clock)

    def one_pass(hour: int) -> Passed:
        clock[0] = hours(hour)
        request = steps(step()).model_copy(update={"last_try_backend_id": name})
        handler = HandlerWorkDriveQueue(
            open_queue=lambda: held,
            umbrella_tickets=lambda: (),
            open_criteria=delivers(),
            read_route=routed,
            clock=lambda: clock[0],
        )
        return Passed(handler.handle(request))

    one_pass(0)
    one_pass(2)
    result = one_pass(4)
    assert [r.backend_id for r in result.requests] == pinned
    assert [e.reason for e in result.exceptions] == reasons


def test_work_drive_places_once_a_try_left_leased_is_taken_again() -> None:
    clock = [NOW]
    held = queue(clock)
    lane = "reading2-alpha-7-a1b2c3d4-v"
    # The pass that took the lease ended before it completed it, so nothing was sent.
    assert held.lease(lane, "node_work_drive_queue_effect")
    clock[0] = hours(2)
    result = place(held, steps(step()), at=clock[0])
    assert [(job.lane, job.attempt) for job in result.sent] == [(lane, 1)]
    assert [r.metadata["attempt"] for r in result.requests] == ["1"]
    assert held.row(f"{lane}#2") is None


def test_work_drive_unread_is_named_unread_queue_sends_nothing() -> None:
    def broken() -> HandlerFloorFillWorkQueue:
        raise ValueError("store-dsn-unset")

    result = HandlerWorkDriveQueue(
        open_queue=broken, umbrella_tickets=lambda: (), clock=lambda: NOW
    ).handle(steps(step()))
    assert isinstance(result, ModelWorkDriveQueued)
    assert (result.sent, result.unread) == ((), "unread: ValueError")


def test_work_drive_places_once_no_delivered_criterion_is_an_exception() -> None:
    held = queue()
    result = place(held, steps(step()), labels=())
    assert [e.reason for e in result.exceptions] == ["no_delivered_criterion"]
    assert result.requests == ()


def test_work_drive_places_once_a_new_head_is_a_new_job() -> None:
    held = queue()
    place(held, steps(step()))
    result = place(held, steps(step(head="b" * 40)))
    assert [job.head for job in result.sent] == ["b" * 40]
    assert result.skipped == {}


def test_work_drive_places_once_a_refused_line_still_due_is_raised_at_once() -> None:
    held = queue()
    lane = "reading2-alpha-7-a1b2c3d4-v"
    assert held.lease(lane, "placer")
    assert held.refuse(lane, "placer", "no host")
    result = place(held, steps(step()))
    assert result.requests == ()
    assert [e.reason for e in result.exceptions] == ["ended_without_result"]


def test_work_drive_places_once_two_due_steps_of_one_change_give_one_request() -> None:
    result = place(queue(), steps(step(), step(head="b" * 40)))
    assert [job.head for job in result.sent] == [HEAD]
    assert result.skipped == {"change_already_queued": 1}


@pytest.mark.parametrize("missing", [{"head": None}, {"obligation_id": None}])
def test_work_drive_places_once_a_due_step_with_no_head_is_raised(
    missing: dict[str, Any],
) -> None:
    held = queue()
    result = place(held, steps(step(**missing)))
    assert result.requests == ()
    assert [e.reason for e in result.exceptions] == ["no_head"]
    assert held.documents() == {}


def test_work_drive_places_once_refusals_do_not_stop_a_reader() -> None:
    (job,) = place(queue(), steps(step(refusals=5))).sent
    assert job.lane.startswith("reading2-")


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


async def published_by_one_pass(placing: bool) -> list[str]:
    """The topics the runtime adapter publishes on the bus for one pass of the declared golden case."""
    contract = Path(handler_work_drive_queue.__file__).parents[1] / "contract.yaml"
    node = support.load_node(contract)
    (case,) = (c for c in node.scenario.cases if c.case_name.startswith("golden_"))
    payload = {**case.input.payload, "placing": placing}
    sent = case.input.model_copy(update={"payload": payload})
    run = await node.run(case.model_copy(update={"input": sent}))
    assert (run.handler_error, run.timed_out) == (None, False)
    return [event.topic for event in run.events]


async def test_work_drive_places_once_a_pass_publishes_the_command_then_its_answer() -> (
    None
):
    assert await published_by_one_pass(placing=True) == [
        "onex.cmd.omnimarket.delegate-skill.v1",
        "onex.evt.omnimarket.work-drive-queued.v1",
    ]


async def test_work_drive_places_once_a_pass_with_the_switch_off_publishes_no_command() -> (
    None
):
    assert await published_by_one_pass(placing=False) == [
        "onex.evt.omnimarket.work-drive-queued.v1"
    ]


def test_work_drive_places_once_jobs_alive_are_held_to_the_limit() -> None:
    request = steps(step(7), step(8), step(9)).model_copy(
        update={"max_jobs_alive": 3, "live_job_lanes": ("reading2-alpha-1-abc-v",)}
    )
    answered = place(queue(), request)
    assert [job.number for job in answered.sent] == [7, 8]
    assert answered.skipped == {"alive_limit": 1}


def test_work_drive_places_once_a_sent_job_still_due_counts_as_a_job_alive() -> None:
    held = queue()
    limit = {"max_jobs_alive": 1}
    first = place(held, steps(step(7)).model_copy(update=limit))
    # The new step comes first in the pass, so the sent job counts before it is met.
    older = step(8, since="2026-12-30T20:00:00Z")
    again = place(held, steps(step(7), older).model_copy(update=limit))
    assert [job.number for job in first.sent] == [7]
    assert again.sent == ()
    assert again.skipped == {"alive_limit": 1, "already_sent": 1}


def test_work_drive_places_once_a_jobs_alive_limit_of_zero_sends_nothing() -> None:
    held = queue()
    result = place(held, steps(step()).model_copy(update={"max_jobs_alive": 0}))
    assert result.sent == ()
    assert result.skipped == {"alive_limit": 1}
    assert held.documents() == {}


@pytest.mark.parametrize(
    ("closed_as", "sent"), [(None, []), ("done", [8]), ("refused", [8])]
)
def test_work_drive_places_once_only_a_waiting_line_is_a_job_alive(
    closed_as: str | None, sent: list[int]
) -> None:
    held = queue()
    lane = "reading2-alpha-1-abc-v"
    held.enqueue_documents({lane: f"{lane}\tOMN-9\talpha\tlab\talpha#1\tbrief\tsonnet"})
    if closed_as is not None:
        assert held.lease(lane, "placer")
        if closed_as == "done":
            assert held.complete(lane, "placer")
        else:
            assert held.refuse(lane, "placer", "no host")
    result = place(held, steps(step(8)).model_copy(update={"max_jobs_alive": 1}))
    assert [job.number for job in result.sent] == sent


def limited(*changes: ModelWorkDriveStep) -> ModelWorkDriveSteps:
    return steps(*changes).model_copy(update={"max_jobs_alive": 1})


def writer_step(number: int = 7, **changes: Any) -> ModelWorkDriveStep:
    return step(number, owner="writer", reason="refused", **changes)


def test_work_drive_places_once_a_job_past_its_bound_is_not_alive() -> None:
    clock = [NOW]
    held = queue(clock)
    place(held, limited(step()))
    later = NOW + timedelta(seconds=3601)
    clock[0] = later
    again = place(held, limited(step()), at=later)
    assert [(job.number, job.attempt) for job in again.sent] == [(7, 2)]


def test_work_drive_places_once_a_sent_writer_job_counts_as_alive() -> None:
    held = queue()
    assert len(place(held, limited(writer_step())).sent) == 1
    other = step(8, since="2026-12-30T20:30:00Z")
    again = place(held, limited(writer_step(), other))
    assert again.sent == ()
    assert again.skipped == {"already_sent": 1, "alive_limit": 1}


def test_work_drive_places_once_the_newest_try_of_a_job_counts_as_alive() -> None:
    clock = [NOW]
    held = queue(clock)
    place(held, limited(step()))
    later = NOW + timedelta(seconds=3601)
    clock[0] = later
    place(held, limited(step()), at=later)
    again = place(
        held, limited(step(), step(8, since="2026-12-30T20:30:00Z")), at=later
    )
    assert again.sent == ()
    assert again.skipped == {"already_sent": 1, "alive_limit": 1}
