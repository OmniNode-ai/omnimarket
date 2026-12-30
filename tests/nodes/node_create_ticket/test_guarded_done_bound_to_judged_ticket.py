# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Done that names what it was judged on is written only for exactly these (OMN-28608 AC6).

The real ticket node and the real write effect run against the in-memory ticket system of
``linear_ticket_system_fake``. Every expected answer here is written by hand.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_guarded_done import ModelExpectedTicket
from omnimarket.models.ticket_rate_limit import TicketRateLimitedError
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    ModelCreateTicketRequest,
    ModelTicketGuardDecision,
    checked_data,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearTicketNode,
)
from tests.nodes.node_create_ticket.linear_ticket_system_fake import (
    ISSUE_ID,
    OWNER_ID,
    OWNER_NAME,
    TICKET,
    UPDATED_AT,
    WRITER_ID,
    TicketSystem,
    edit,
    foreign_issue,
    lost,
    rate_limited,
)
from tests.nodes.node_create_ticket.unguarded_recorder import REQUESTS, record

pytestmark = [pytest.mark.unit]

EXPECTED = {
    "issue_id": ISSUE_ID,
    "state_id": "st-review",
    "assignee_id": OWNER_ID,
    "updated_at": UPDATED_AT,
}

# The adapter's own question inside its update that is about no issue: its answer
# names a state, so another issue cannot stand in it. It has its own cases below.
ADAPTER_CALLS = frozenset({"GetWorkflowState"})


class _Guard:
    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision:
        return ModelTicketGuardDecision(admitted=True, guard_path="stand-in")


class Writer(HandlerCreateTicket):
    def _linear_api_key(self) -> str:
        return "test-credential"


def writer() -> Writer:
    # Its own read copies: a rate limit of one case blocks no other.
    return Writer(ticket_guard=_Guard(), read_copies=TicketReadCopies())


@pytest.fixture
def system(monkeypatch: pytest.MonkeyPatch) -> TicketSystem:
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER_NAME)
    monkeypatch.delenv("ONEX_AUTOMATION_ACTOR_ID", raising=False)
    return TicketSystem(monkeypatch)


def request(**changes: Any) -> ModelCreateTicketRequest:
    fields: dict[str, Any] = {
        "operation": "transition",
        "ticket_id": TICKET,
        "state": "Done",
        "expected": dict(EXPECTED),
        "readback_attempts": 2,
        "readback_delay_s": 0,
    }
    fields.update(changes)
    return ModelCreateTicketRequest.model_validate(fields)


def run(**changes: Any) -> tuple[str, str]:
    """``(word, refusal)`` of one guarded request."""
    result = writer().handle(request(**changes))
    assert result.guarded_answer is not None
    return str(result.guarded_answer), result.refusal


def not_written(system: TicketSystem, refusal: str) -> None:
    assert run() == ("not_written", refusal)
    assert system.mutations == []
    assert system.comments == []


def unresolved(system: TicketSystem) -> None:
    assert run() == ("unresolved", "done_unresolved")
    assert len(system.mutations) == 1, "written once and never undone"
    assert system.comments == []


# -- the fault of the road without expected --------------------------------------
def test_without_expected_an_ordinary_done_passes(system: TicketSystem) -> None:
    result = writer().handle(request(expected=None))
    assert result.status == "transitioned"
    assert len(system.mutations) == 1


def test_without_expected_a_reassignment_between_read_and_move_is_written(
    system: TicketSystem,
) -> None:
    system.before[("GetIssueStateHistory", 1)] = lambda: system.reassign(None)
    result = writer().handle(request(expected=None))
    assert result.status == "transitioned"
    assert len(system.mutations) == 1


# -- written only for exactly these ----------------------------------------------
def test_the_judged_ticket_is_written_and_reads_done(system: TicketSystem) -> None:
    result = writer().handle(request())
    assert (str(result.guarded_answer), result.status) == (
        "reads_done",
        "transitioned",
    )
    assert system.mutations == [{"id": ISSUE_ID, "input": {"stateId": "st-done"}}]
    assert system.gate_runs == 1
    before_write = system.calls[: system.calls.index("UpdateIssue")]
    own = [c for c in before_write if c not in ADAPTER_CALLS]
    assert own[-1] == "GetGuardedLastRead", "the last read before the write is fresh"


@pytest.mark.parametrize("at_call", ["GetTicketSnapshot", "GetGuardedLastRead"])
def test_a_reassignment_before_a_judged_read_is_refused(
    system: TicketSystem, at_call: str
) -> None:
    system.before[(at_call, 1)] = lambda: system.reassign(("user-other", OWNER_NAME))
    not_written(system, "done_expected_changed")


def test_a_move_to_paused_is_refused(system: TicketSystem) -> None:
    system.person_moves("st-paused")
    not_written(system, "done_expected_changed")


def test_an_assignee_missing_from_the_answer_is_unread(system: TicketSystem) -> None:
    system.spoil[("GetGuardedLastRead", 1)] = edit(
        lambda body: body["data"]["issue"].pop("assignee")
    )
    not_written(system, "done_expected_unread")


# -- the two decisions, over the writer's own entry --------------------------------
def answer_text(**issue: Any) -> str:
    record: dict[str, Any] = {
        "id": ISSUE_ID,
        "identifier": TICKET,
        "description": "body",
        "state": {"id": "st-review"},
        "assignee": {"id": OWNER_ID},
        "updatedAt": UPDATED_AT,
    }
    record.update(issue)
    return json.dumps({"data": {"viewer": {"id": WRITER_ID}, "issue": record}})


def verdict(system: TicketSystem, answer: str, **expected: Any) -> str:
    """How the writer's first read judges ``answer``: match, changed or unread."""
    system.calls.clear()
    system.spoil[("GetTicketSnapshot", 1)] = lambda _sent: (200, {}, _body(answer))
    _, refusal = run(expected={**EXPECTED, **expected})
    refused = {"done_expected_changed": "changed", "done_expected_unread": "unread"}
    if system.calls == ["GetTicketSnapshot"] and refusal in refused:
        return refused[refusal]
    return "match"


def _body(answer: str) -> Any:
    try:
        return json.loads(answer)
    except ValueError:
        return answer


@pytest.mark.parametrize(
    ("answer", "expected_changes", "want"),
    [
        (answer_text(), {}, "match"),
        (answer_text(assignee=None), {"assignee_id": None}, "match"),
        (answer_text(assignee=None), {}, "changed"),
    ],
)
def test_the_verdict_on_a_whole_answer(
    system: TicketSystem, answer: str, expected_changes: dict[str, Any], want: str
) -> None:
    assert verdict(system, answer, **expected_changes) == want


@pytest.mark.parametrize(
    "answer",
    [
        answer_text(assignee={"id": "  "}),
        answer_text(state=None),
        json.dumps(
            {
                "data": json.loads(answer_text(assignee=None))["data"],
                "errors": [{"path": ["issue", "assignee"], "message": "no"}],
            }
        ),
    ],
)
def test_an_answer_that_is_not_whole_is_unread_never_unassigned(
    system: TicketSystem, answer: str
) -> None:
    assert verdict(system, answer, assignee_id=None) == "unread"


# -- one target state named Done of type completed -------------------------------
def test_a_done_that_is_not_completed_is_refused(system: TicketSystem) -> None:
    system.states["st-done"]["type"] = "started"
    not_written(system, "done_target_refused")


def test_two_states_that_fit_are_refused(system: TicketSystem) -> None:
    system.states["st-done-2"] = {
        "id": "st-done-2",
        "name": "Done",
        "type": "completed",
    }
    not_written(system, "done_target_refused")


def test_a_state_list_with_another_page_is_unread(system: TicketSystem) -> None:
    def more(body: Any) -> None:
        states = body["data"]["issue"]["team"]["states"]
        states["pageInfo"] = {"hasNextPage": True}

    system.spoil[("GetGuardedTargetState", 1)] = edit(more)
    not_written(system, "done_target_unread")


# -- the history read whole ------------------------------------------------------
@pytest.mark.parametrize(
    "page_info",
    [
        {"hasNextPage": None, "endCursor": None},
        {"hasNextPage": True, "endCursor": ""},
        {"hasNextPage": True},
    ],
)
def test_a_cut_history_before_the_write_is_refused(
    system: TicketSystem, page_info: dict[str, Any]
) -> None:
    system.spoil[("GetGuardedStateHistory", 1)] = edit(
        lambda body: body["data"]["issue"]["history"].update(pageInfo=page_info)
    )
    not_written(system, "done_history_unread")


# -- unresolved after the call, never undone ------------------------------------
def test_a_move_the_history_does_not_show_is_unresolved(system: TicketSystem) -> None:
    system.records_history = False
    unresolved(system)


def test_a_person_moving_as_well_is_unresolved(system: TicketSystem) -> None:
    system.before[("GetGuardedStateHistory", 2)] = lambda: system.person_moves(
        "st-paused"
    )
    unresolved(system)


def test_a_mutation_answer_for_another_issue_is_unresolved(
    system: TicketSystem,
) -> None:
    system.spoil[("UpdateIssue", 1)] = edit(foreign_issue)
    unresolved(system)


# -- every remote answer names the issue ----------------------------------------
def test_each_remote_call_answering_for_another_issue_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER_NAME)
    clean = TicketSystem(monkeypatch)
    assert run() == ("reads_done", "")
    seen: dict[str, int] = {}
    calls: list[tuple[str, int, bool]] = []
    written = False
    for name in clean.calls:
        seen[name] = seen.get(name, 0) + 1
        written = written or name == "UpdateIssue"
        if name not in ADAPTER_CALLS:
            calls.append((name, seen[name], written))
    assert len(calls) == 8, calls

    for name, nth, after_write in calls:
        system = TicketSystem(monkeypatch)
        system.spoil[(name, nth)] = edit(foreign_issue)
        word, _ = run()
        assert system.calls.count(name) >= nth, (name, nth)
        assert word == ("unresolved" if after_write else "not_written"), (name, nth)
        assert len(system.mutations) == int(after_write), (name, nth)
        assert system.comments == [], (name, nth)


# -- taken only on a transition to Done -----------------------------------------
@pytest.mark.parametrize(
    "changes",
    [
        {"state": "Canceled"},
        {"operation": "comment", "body": "b", "state": ""},
        {"operation": "create", "title": "t", "state": "", "ticket_id": None},
    ],
)
def test_expected_is_refused_at_the_entry(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="expected is only valid"):
        request(**changes)


@pytest.mark.parametrize(
    "missing", ["issue_id", "state_id", "assignee_id", "updated_at"]
)
def test_all_keys_of_expected_are_required(missing: str) -> None:
    fields = dict(EXPECTED)
    del fields[missing]
    with pytest.raises(ValidationError, match=missing):
        request(expected=fields)


def test_a_guarded_dry_run_writes_nothing(system: TicketSystem) -> None:
    assert run(dry_run=True) == ("not_written", "")
    assert system.mutations == []


# -- a request without expected is as before -------------------------------------
def command(**changes: Any) -> ModelTicketWriteRequest:
    fields: dict[str, Any] = {
        "operation": "transition",
        "ticket_id": TICKET,
        "state": "Done",
        "correlation_id": UUID(int=1),
        "idempotency_key": "k-1",
        "requested_by_lane": "lane-a",
    }
    fields.update(changes)
    return ModelTicketWriteRequest.model_validate(fields)


# Printed by the models of the merge base for the request of ``command()``.
BASE_COMMAND = (
    '{"operation":"transition","title":"","description":"","draft":null,"draft_id":null,'
    '"correlation_id":"00000000-0000-0000-0000-000000000001","ticket_id":"OMN-91001",'
    '"ticket_ids":[],"readback_attempts":5,"readback_delay_s":2.0,"read_timeout_s":30.0,'
    '"max_age_s":0.0,"body":"","state":"Done","query":"","assignee":"","limit":20,'
    '"repo":null,"parent":null,"blocked_by":[],"dry_run":false,"team":"Omninode",'
    '"allow_arch_violation":false,"pillar":null,"day":"","from_project":"","project":"",'
    '"criterion_label":"","criterion_line":"","replacement_line":"",'
    '"requesting_principal":"","idempotency_key":"k-1","requested_by_lane":"lane-a",'
    '"requested_by_run":null}'
)


def test_a_request_without_expected_is_byte_for_byte_as_before() -> None:
    assert command().model_dump_json() == BASE_COMMAND
    assert "expected" not in command().model_dump(mode="json", exclude_unset=True)


def test_a_null_assignee_stays_inside_expected() -> None:
    sent = command(expected={**EXPECTED, "assignee_id": None}).model_dump(mode="json")
    assert sent["expected"] == {
        "issue_id": ISSUE_ID,
        "state_id": "st-review",
        "assignee_id": None,
        "updated_at": UPDATED_AT,
    }


def test_an_ordinary_answer_carries_no_new_word(system: TicketSystem) -> None:
    result = writer().handle(request(expected=None))
    assert "guarded_answer" not in result.model_dump(mode="json")


# Captured by unguarded_recorder on merge base 0975604fe53322dbb0f5e47a4eadf6fe8f0a7a7d.
RECORDED = json.loads(
    Path(__file__).with_name("recorded_without_expected.json").read_text()
)


@pytest.mark.parametrize("kind", sorted(REQUESTS))
def test_every_request_a_present_caller_sends_is_sent_and_answered_as_before(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    seen = record(monkeypatch, kind)
    expected_calls = RECORDED[kind]["calls"]
    if kind in {"read", "read_batch"}:
        # #9507 adds exactly issue.id and state.id to GetTicketSnapshot.
        # Keep the original merge-base record and compare every other field.
        [snapshot] = expected_calls
        before = "issue(id: $id) { identifier title description url state { name type }"
        after = "issue(id: $id) { id identifier title description url state { id name type }"
        assert snapshot["query"].count(before) == 1
        expected_calls = [
            {**snapshot, "query": snapshot["query"].replace(before, after)}
        ]
    assert seen["calls"] == expected_calls
    assert seen["answer"] == RECORDED[kind]["answer"]


# -- the write effect ------------------------------------------------------------
async def send(
    effect: HandlerLinearTicketWriteEffect, **changes: Any
) -> ModelTicketWriteCompleted | ModelTicketWriteFailed:
    fields: dict[str, Any] = {
        "expected": dict(EXPECTED),
        "readback_attempts": 2,
        "readback_delay_s": 0,
    }
    fields.update(changes)
    answer = await effect.handle(command(**fields))
    assert not isinstance(answer, tuple)
    return answer


def effect() -> HandlerLinearTicketWriteEffect:
    return HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: writer())


@pytest.mark.asyncio
async def test_the_word_reaches_the_completed_terminal(system: TicketSystem) -> None:
    answer = await send(effect())
    assert isinstance(answer, ModelTicketWriteCompleted)
    assert str(answer.result.guarded_answer) == "reads_done"


@pytest.mark.asyncio
async def test_the_word_reaches_the_failed_terminal(system: TicketSystem) -> None:
    system.person_moves("st-paused")
    answer = await send(effect())
    assert isinstance(answer, ModelTicketWriteFailed)
    assert (answer.reason, str(answer.guarded_answer)) == (
        "done_expected_changed",
        "not_written",
    )


@pytest.mark.asyncio
async def test_the_same_key_with_another_expectation_is_a_conflict(
    system: TicketSystem,
) -> None:
    write = effect()
    first = await send(write)
    assert isinstance(first, ModelTicketWriteCompleted)
    other = await send(write, expected={**EXPECTED, "assignee_id": None})
    assert isinstance(other, ModelTicketWriteFailed)
    assert other.reason == "idempotency_conflict"
    assert str(other.guarded_answer) == "not_written"
    assert len(system.mutations) == 1
    assert WRITER_ID in str(system.history[-1]["actor"])


# -- the ticket is read again right before it is written --------------------------
GUARDED_SEQUENCE = [
    "GetTicketSnapshot",
    "GetGuardedTargetState",
    "GetGuardedStateHistory",
    "GetWorkflowState",
    "GetIssue",
    "gate",
    "GetGuardedLastRead",
    "UpdateIssue",
    "GetGuardedStateHistory",
    "GetTicketSnapshot",
]

# The calls of a Done without expected, recorded at the merge base.
PLAIN_SEQUENCE = [
    "GetIssue",
    "GetIssueTeamState",
    "GetIssueTeamState",
    "GetIssueStateHistory",
    "GetIssueTeamState",
    "GetWorkflowState",
    "GetIssue",
    "gate",
    "UpdateIssue",
    "GetIssue",
    "GetIssueStateHistory",
]


@pytest.mark.asyncio
async def test_nothing_changed_during_the_gate_is_written_in_this_order(
    system: TicketSystem,
) -> None:
    answer = await send(effect())
    assert isinstance(answer, ModelTicketWriteCompleted)
    assert str(answer.result.guarded_answer) == "reads_done"
    assert system.trace == GUARDED_SEQUENCE


@pytest.mark.parametrize(
    "change",
    [
        lambda system: system.reassign(("user-other", OWNER_NAME)),
        lambda system: system.person_moves("st-paused"),
    ],
    ids=["assignee", "state"],
)
@pytest.mark.asyncio
async def test_a_ticket_changed_during_the_gate_is_not_written(
    system: TicketSystem, change: Callable[[TicketSystem], None]
) -> None:
    system.during_gate = lambda: change(system)
    answer = await send(effect())
    assert system.gate_runs == 1
    assert system.mutations == [], "a ticket that changed is not written"
    assert isinstance(answer, ModelTicketWriteFailed)
    assert (answer.reason, str(answer.guarded_answer)) == (
        "done_expected_changed",
        "not_written",
    )


def no_issue_id(body: Any) -> None:
    del body["data"]["issue"]["id"]


@pytest.mark.parametrize(
    "spoilt", [foreign_issue, no_issue_id], ids=["other-issue", "no-id"]
)
@pytest.mark.asyncio
async def test_the_adapters_own_read_must_name_the_issue(
    system: TicketSystem, spoilt: Callable[[Any], None]
) -> None:
    system.spoil[("GetIssue", 1)] = edit(spoilt)
    answer = await send(effect())
    assert system.gate_runs == 0, "no receipt is judged for another ticket"
    assert system.mutations == []
    assert isinstance(answer, ModelTicketWriteFailed)
    assert (answer.reason, str(answer.guarded_answer)) == (
        "done_expected_unread",
        "not_written",
    )


def test_a_done_without_expected_makes_the_calls_it_made_before(
    system: TicketSystem,
) -> None:
    result = writer().handle(request(expected=None))
    assert result.status == "transitioned"
    assert system.trace == PLAIN_SEQUENCE


# -- nine further guarded behaviours -------------------------------------------
def test_errors_next_to_whole_data_is_not_used(system: TicketSystem) -> None:
    system.spoil[("GetGuardedTargetState", 1)] = edit(
        lambda body: body.setdefault("errors", [{"message": "no"}])
    )
    not_written(system, "done_target_unread")


def test_an_assignee_not_admitted_is_refused(
    system: TicketSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", "someone else")
    not_written(system, "assigned_to_other_principal")


def test_a_ticket_already_in_done_is_not_written_again(system: TicketSystem) -> None:
    system.person_moves("st-done")
    judged = {**EXPECTED, "state_id": "st-done", "updated_at": system.updated_at}
    assert run(expected=judged) == (
        "not_written",
        "done_already_in_state",
    )
    assert system.mutations == []
    assert system.comments == []


def test_two_new_moves_after_the_write_are_unresolved(system: TicketSystem) -> None:
    def two_moves() -> None:
        system.person_moves("st-paused")
        system.person_moves("st-done")

    system.before[("GetGuardedStateHistory", 2)] = two_moves
    unresolved(system)


def test_the_one_new_move_by_somebody_else_is_unresolved(system: TicketSystem) -> None:
    system.records_history = False
    system.before[("GetGuardedStateHistory", 2)] = lambda: system.history.append(
        system.move("st-review", "st-done", "user-person", "2026-12-24T21:00:00Z")
    )
    unresolved(system)


def test_a_read_after_the_write_that_no_longer_matches_is_unresolved(
    system: TicketSystem,
) -> None:
    system.before[("GetTicketSnapshot", 2)] = lambda: system.reassign(
        ("user-other", OWNER_NAME)
    )
    unresolved(system)


def test_an_unclear_answer_after_the_call_is_unresolved(system: TicketSystem) -> None:
    system.spoil[("UpdateIssue", 1)] = lost
    unresolved(system)


@pytest.mark.asyncio
async def test_together_requests_with_different_expectations_get_own_answers(
    system: TicketSystem,
) -> None:
    write = effect()
    first, second = await asyncio.gather(
        send(write),
        send(write, expected={**EXPECTED, "assignee_id": None}),
    )
    assert isinstance(first, ModelTicketWriteCompleted)
    assert isinstance(second, ModelTicketWriteFailed), "not the first's answer"
    assert second.reason == "idempotency_conflict"

    system.state_id = "st-review"
    system.history = system.history[:1]
    system.mutations.clear()
    write = effect()
    judged = {**EXPECTED, "updated_at": system.updated_at}
    answers = await asyncio.gather(
        send(write, expected=judged),
        send(write, expected=judged, requested_by_lane="lane-b"),
    )
    completed = sum(isinstance(a, ModelTicketWriteCompleted) for a in answers)
    assert completed == 1, "a request of another lane never takes this answer"
    assert sum(isinstance(a, ModelTicketWriteFailed) for a in answers) == 1


@pytest.mark.asyncio
async def test_a_failure_after_the_write_is_unresolved_never_not_written(
    system: TicketSystem,
) -> None:
    class FailsAfterwards(Writer):
        def handle(self, request: Any) -> Any:
            super().handle(request)
            raise RuntimeError("after the write")

    failing = HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: FailsAfterwards(
            ticket_guard=_Guard(), read_copies=TicketReadCopies()
        )
    )
    answer = await send(failing)
    assert isinstance(answer, ModelTicketWriteFailed)
    assert str(answer.guarded_answer) == "unresolved"


# -- the closer's own request ----------------------------------------------------
def closer_done_request(tmp_path: Path) -> dict[str, object]:
    """What the sprint closer asks of the write effect when it sets a ticket Done."""
    sent: list[dict[str, object]] = []

    def keep(payload: dict[str, object]) -> dict[str, object]:
        sent.append(payload)
        return {}

    LinearTicketNode(run=keep, state_dir=tmp_path).set_done(
        TICKET, ModelExpectedTicket.model_validate(EXPECTED)
    )
    (payload,) = sent
    return payload


@pytest.mark.asyncio
async def test_the_closer_request_with_expected_is_not_written_to_a_paused_ticket(
    system: TicketSystem, tmp_path: Path
) -> None:
    system.during_gate = lambda: system.person_moves("st-paused")
    answer = await send(effect(), **closer_done_request(tmp_path))
    assert system.mutations == []
    assert isinstance(answer, ModelTicketWriteFailed)
    assert answer.reason == "done_expected_changed"


# -- a lost answer before the call ------------------------------------------------
@pytest.mark.parametrize(
    ("call", "nth", "refusal"),
    [
        ("GetWorkflowState", 1, "done_write_not_sent"),
        ("GetIssue", 1, "done_write_not_sent"),
        ("GetGuardedLastRead", 1, "done_expected_unread"),
    ],
    ids=["state-of-the-target", "adapters-own-read", "read-before-the-write"],
)
def test_a_lost_answer_before_the_call_is_a_named_refusal(
    system: TicketSystem, call: str, nth: int, refusal: str
) -> None:
    system.spoil[(call, nth)] = lost
    not_written(system, refusal)


# -- every answer is checked against what was asked --------------------------------
def cut_state(body: Any) -> None:
    state = body["data"]["workflowState"]
    del state["name"], state["type"]


def another_state(body: Any) -> None:
    body["data"]["workflowState"] = {
        "id": "st-paused",
        "name": "Paused",
        "type": "started",
    }


@pytest.mark.parametrize("spoilt", [cut_state, another_state], ids=["cut", "other"])
def test_the_adapters_state_answer_must_be_whole_and_about_the_target(
    system: TicketSystem, spoilt: Callable[[Any], None]
) -> None:
    system.spoil[("GetWorkflowState", 1)] = edit(spoilt)
    not_written(system, "done_target_unread")
    assert system.gate_runs == 0


@pytest.mark.parametrize("changes", [{"type": "started"}, {"name": "Shipped"}])
def test_a_state_answer_that_is_not_done_never_passes_the_receipt_gate_by(
    system: TicketSystem, changes: dict[str, str]
) -> None:
    system.spoil[("GetWorkflowState", 1)] = edit(
        lambda body: body["data"]["workflowState"].update(changes)
    )
    not_written(system, "done_target_refused")
    assert system.gate_runs == 0


# -- the target state is read again with the ticket ---------------------------------
def renamed(system: TicketSystem) -> None:
    system.states["st-done"]["name"] = "Shipped"


def retyped(system: TicketSystem) -> None:
    system.states["st-done"]["type"] = "started"


def second_done(system: TicketSystem) -> None:
    system.states["st-done-2"] = {
        "id": "st-done-2",
        "name": "Done",
        "type": "completed",
    }


def replaced(system: TicketSystem) -> None:
    del system.states["st-done"]
    system.states["st-done-2"] = {
        "id": "st-done-2",
        "name": "Done",
        "type": "completed",
    }


@pytest.mark.parametrize("change", [renamed, retyped, second_done, replaced])
def test_a_target_state_changed_during_the_gate_is_not_written(
    system: TicketSystem, change: Callable[[TicketSystem], None]
) -> None:
    system.during_gate = lambda: change(system)
    not_written(system, "done_target_refused")
    assert system.gate_runs == 1


# -- a rate limit at the last read keeps its retry time ----------------------------
def test_a_rate_limit_at_the_last_read_keeps_its_retry_time(
    system: TicketSystem,
) -> None:
    def limit_the_next_request() -> None:
        system.next_spoil = rate_limited

    system.during_gate = limit_the_next_request
    with pytest.raises(TicketRateLimitedError) as caught:
        writer().handle(request())
    assert caught.value.retry_at is not None
    assert system.mutations == []
    assert system.comments == []


# -- the one rule for answers ------------------------------------------------------
RECORD: dict[str, Any] = {
    "id": ISSUE_ID,
    "identifier": TICKET,
    "title": "t",
    "description": "b",
    "state": {"id": "st-review", "name": "In Review", "type": "started"},
    "assignee": {"id": OWNER_ID},
}
MOVED: dict[str, Any] = {
    **RECORD,
    "state": {"id": "st-done", "name": "Done", "type": "completed"},
}
DONE_STATE = {"id": "st-done", "name": "Done", "type": "completed"}
WHOLE_ANSWERS: dict[str, tuple[dict[str, object], dict[str, Any]]] = {
    "query GetTicketSnapshot": (
        {"id": TICKET},
        {"viewer": {"id": WRITER_ID}, "issue": RECORD},
    ),
    "query GetGuardedLastRead": (
        {"id": TICKET, "name": "Done"},
        {"viewer": {"id": WRITER_ID}, "issue": RECORD},
    ),
    "query GetIssue": ({"id": ISSUE_ID}, {"issue": RECORD}),
    "query GetGuardedTargetState": ({}, {"issue": {"id": ISSUE_ID}}),
    "query GetGuardedStateHistory": ({}, {"issue": {"id": ISSUE_ID}}),
    "query GetWorkflowState": ({"id": "st-done"}, {"workflowState": DONE_STATE}),
    "mutation UpdateIssue": (
        {"id": ISSUE_ID},
        {"issueUpdate": {"success": True, "issue": MOVED}},
    ),
}


def rule(query: str, variables: dict[str, object], body: str | None) -> Any:
    return checked_data(query, variables, body, issue_id=ISSUE_ID, ticket_id=TICKET)


@pytest.mark.parametrize("query", list(WHOLE_ANSWERS))
def test_a_whole_answer_to_what_was_asked_is_used(query: str) -> None:
    variables, data = WHOLE_ANSWERS[query]
    assert rule(query + " { x }", variables, json.dumps({"data": data})) == data


@pytest.mark.parametrize(
    "body",
    [None, "", "[]", "{", '{"data": null}', '{"data": []}'],
)
@pytest.mark.parametrize("query", list(WHOLE_ANSWERS))
def test_an_answer_with_no_data_is_not_used(query: str, body: str | None) -> None:
    assert rule(query + " { x }", WHOLE_ANSWERS[query][0], body) is None


@pytest.mark.parametrize("query", list(WHOLE_ANSWERS))
def test_an_answer_with_errors_is_not_used(query: str) -> None:
    variables, data = WHOLE_ANSWERS[query]
    body = json.dumps({"data": data, "errors": [{"message": "no"}]})
    assert rule(query + " { x }", variables, body) is None


def test_a_query_with_no_rule_is_refused() -> None:
    body = json.dumps({"data": {"issue": RECORD}})
    assert rule("query GetSomethingNew { x }", {"id": ISSUE_ID}, body) is None


def issue_with(**changes: Any) -> dict[str, Any]:
    record = {**RECORD, **changes}
    return {k: v for k, v in record.items() if v != "absent"}


@pytest.mark.parametrize(
    "query", ["query GetTicketSnapshot", "query GetGuardedLastRead", "query GetIssue"]
)
@pytest.mark.parametrize(
    "changes",
    [
        {"id": "uuid-issue-2"},
        {"id": "absent"},
        {"identifier": "OMN-1"},
        {"identifier": "absent"},
    ],
)
def test_an_issue_that_is_not_the_one_asked_for_is_not_used(
    query: str, changes: dict[str, Any]
) -> None:
    data = {"viewer": {"id": WRITER_ID}, "issue": issue_with(**changes)}
    variables = WHOLE_ANSWERS[query][0]
    assert rule(query + " { x }", variables, json.dumps({"data": data})) is None


@pytest.mark.parametrize(
    ("query", "changes"),
    [
        ("query GetTicketSnapshot", {"state": {"name": "In Review"}}),
        ("query GetTicketSnapshot", {"state": {"id": " "}}),
        ("query GetTicketSnapshot", {"assignee": "absent"}),
        ("query GetTicketSnapshot", {"assignee": {}}),
        ("query GetTicketSnapshot", {"description": "absent"}),
        ("query GetGuardedLastRead", {"state": None}),
        ("query GetGuardedLastRead", {"assignee": "absent"}),
        ("query GetIssue", {"title": "absent"}),
        ("query GetIssue", {"description": "absent"}),
        ("query GetIssue", {"description": 1}),
    ],
)
def test_a_cut_issue_is_not_used(query: str, changes: dict[str, Any]) -> None:
    data = {"viewer": {"id": WRITER_ID}, "issue": issue_with(**changes)}
    variables = WHOLE_ANSWERS[query][0]
    assert rule(query + " { x }", variables, json.dumps({"data": data})) is None


@pytest.mark.parametrize(
    "query", ["query GetTicketSnapshot", "query GetGuardedLastRead"]
)
def test_a_read_that_does_not_say_who_reads_is_not_used(query: str) -> None:
    body = json.dumps({"data": {"issue": RECORD}})
    assert rule(query + " { x }", WHOLE_ANSWERS[query][0], body) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "st-paused"},
        {"name": ""},
        {"name": "absent"},
        {"type": "absent"},
    ],
)
def test_a_workflow_state_that_is_not_whole_or_asked_is_not_used(
    changes: dict[str, str],
) -> None:
    state = {k: v for k, v in {**DONE_STATE, **changes}.items() if v != "absent"}
    body = json.dumps({"data": {"workflowState": state}})
    assert rule("query GetWorkflowState { x }", {"id": "st-done"}, body) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"success": False},
        {"success": "true"},
        {"issue": issue_with(id="uuid-issue-2")},
        {"issue": issue_with(identifier="OMN-1")},
        {"issue": RECORD},
        {"issue": [MOVED, MOVED]},
        {"issue": {**MOVED, "state": {**DONE_STATE, "name": "Shipped"}}},
    ],
)
def test_a_move_answer_that_does_not_show_the_move_is_not_used(
    changes: dict[str, Any],
) -> None:
    update = {"success": True, "issue": MOVED, **changes}
    body = json.dumps({"data": {"issueUpdate": update}})
    assert rule("mutation UpdateIssue { x }", {"id": ISSUE_ID}, body) is None


@pytest.mark.parametrize(
    ("query", "changes"),
    [
        ("query GetTicketSnapshot", {"assignee": None}),
        ("query GetTicketSnapshot", {"description": None}),
        ("query GetGuardedLastRead", {"assignee": None}),
        ("query GetGuardedLastRead", {"title": "absent", "description": "absent"}),
        ("query GetIssue", {"state": {"name": "In Review"}, "assignee": None}),
        ("query GetIssue", {"description": None}),
        ("query GetIssue", {"identifier": TICKET.lower()}),
    ],
)
def test_what_a_real_answer_may_leave_empty_is_still_whole(
    query: str, changes: dict[str, Any]
) -> None:
    data = {"viewer": {"id": WRITER_ID}, "issue": issue_with(**changes)}
    variables = WHOLE_ANSWERS[query][0]
    assert rule(query + " { x }", variables, json.dumps({"data": data})) == data


# -- every remote call against every way its answer can go wrong -------------------
def nothing(body: Any) -> None:
    body["data"] = {}


def two_of(key: str) -> Callable[[Any], None]:
    def _change(body: Any) -> None:
        holder = body["data"].get("issueUpdate", body["data"])
        holder[key] = [holder[key], holder[key]]

    return _change


def twice_in_list(path: str) -> Callable[[Any], None]:
    """The same entry of one list of the issue a second time."""

    def _change(body: Any) -> None:
        found = body["data"]["issue"]
        for part in path.split("."):
            found = found[part]
        found.append(dict(found[0]))

    return _change


def drop(*path: str) -> Callable[[Any], None]:
    def _change(body: Any) -> None:
        found = body["data"]
        for part in path[:-1]:
            found = found[part]
        del found[path[-1]]

    return _change


def more_states(body: Any) -> None:
    body["data"]["issue"]["team"]["states"]["pageInfo"] = {"hasNextPage": True}


def more_history(body: Any) -> None:
    body["data"]["issue"]["history"]["pageInfo"] = {"hasNextPage": True}


def foreign_state(body: Any) -> None:
    body["data"]["workflowState"]["id"] = "st-other"


RATE = "raises the rate limit with its retry time"
UNRESOLVED = "done_unresolved"
FAULTS = ("missing", "cut", "foreign", "doubled", "late", "rate limited")

# call, which of that name, the four ways to spoil its body, then the six results in
# the order of FAULTS.
BEFORE_THE_WRITE: list[tuple[str, int, tuple[Any, ...], tuple[str, ...]]] = [
    (
        "GetTicketSnapshot",
        1,
        (nothing, drop("issue", "state"), foreign_issue, two_of("issue")),
        ("done_expected_unread",) * 5 + (RATE,),
    ),
    (
        "GetGuardedTargetState",
        1,
        (nothing, more_states, foreign_issue, twice_in_list("team.states.nodes")),
        (
            "done_target_unread",
            "done_target_unread",
            "done_target_unread",
            "done_target_refused",
            "done_target_unread",
            RATE,
        ),
    ),
    (
        "GetGuardedStateHistory",
        1,
        (nothing, more_history, foreign_issue, twice_in_list("history.nodes")),
        ("done_history_unread",) * 5 + (RATE,),
    ),
    (
        "GetWorkflowState",
        1,
        (
            nothing,
            drop("workflowState", "type"),
            foreign_state,
            two_of("workflowState"),
        ),
        ("done_target_unread",) * 4 + ("done_write_not_sent", RATE),
    ),
    (
        "GetIssue",
        1,
        (nothing, drop("issue", "description"), foreign_issue, two_of("issue")),
        ("done_expected_unread",) * 4 + ("done_write_not_sent", RATE),
    ),
    (
        "GetGuardedLastRead",
        1,
        (nothing, more_states, foreign_issue, twice_in_list("team.states.nodes")),
        (
            "done_expected_unread",
            "done_target_unread",
            "done_expected_unread",
            "done_target_refused",
            "done_expected_unread",
            RATE,
        ),
    ),
]
AFTER_THE_WRITE: list[tuple[str, int, tuple[Any, ...]]] = [
    (
        "UpdateIssue",
        1,
        (
            nothing,
            drop("issueUpdate", "issue", "state"),
            foreign_issue,
            two_of("issue"),
        ),
    ),
    (
        "GetGuardedStateHistory",
        2,
        (nothing, more_history, foreign_issue, twice_in_list("history.nodes")),
    ),
    (
        "GetTicketSnapshot",
        2,
        (nothing, drop("issue", "assignee"), foreign_issue, two_of("issue")),
    ),
]


def cells() -> list[Any]:
    rows = [(*row[:3], row[3], 0) for row in BEFORE_THE_WRITE]
    rows += [(*row, (UNRESOLVED,) * 6, 1) for row in AFTER_THE_WRITE]
    out = []
    for name, nth, bodies, results, writes in rows:
        spoils = [*(edit(b) for b in bodies), lost, rate_limited]
        for fault, spoil, result in zip(FAULTS, spoils, results, strict=True):
            label = f"{name}-{nth}-{fault}"
            out.append(pytest.param(name, nth, spoil, result, writes, id=label))
    return out


@pytest.mark.parametrize(("name", "nth", "spoil", "result", "writes"), cells())
def test_the_table_of_answers(
    system: TicketSystem,
    name: str,
    nth: int,
    spoil: Any,
    result: str,
    writes: int,
) -> None:
    system.spoil[(name, nth)] = spoil
    if result == RATE:
        with pytest.raises(TicketRateLimitedError) as caught:
            writer().handle(request())
        assert caught.value.retry_at is not None, "the retry time is kept"
    else:
        word = "unresolved" if writes else "not_written"
        assert run() == (word, result)
    assert system.calls.count(name) >= nth, "the spoilt call was made"
    assert len(system.mutations) == writes
    assert system.comments == []


def test_a_history_entry_listed_on_two_pages_is_unread(system: TicketSystem) -> None:
    system.history_page_size = 1
    system.history.append(dict(system.history[0]))
    not_written(system, "done_history_unread")
