# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Done that names what it was judged on is written only for exactly these (OMN-28608 AC6).

The real ticket node and the real write effect run against the in-memory ticket system of
``linear_ticket_system_fake``. Every expected answer here is written by hand.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    ModelCreateTicketRequest,
    ModelTicketGuardDecision,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_create_ticket.linear_ticket_system_fake import (
    ISSUE_ID,
    OWNER_ID,
    OWNER_NAME,
    TICKET,
    WRITER_ID,
    TicketSystem,
    edit,
    foreign_issue,
)

pytestmark = [pytest.mark.unit]

EXPECTED = {"issue_id": ISSUE_ID, "state_id": "st-review", "assignee_id": OWNER_ID}

# The calls the infra adapter makes by itself inside its update. The writer sees no
# issue id in them; the adapter's own comparison is a later change in its repository.
ADAPTER_CALLS = frozenset({"GetWorkflowState", "GetIssue"})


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
    assert own[-1] == "GetTicketSnapshot", "the last read before the write is fresh"


@pytest.mark.parametrize("at_call", [1, 2])
def test_a_reassignment_before_a_judged_read_is_refused(
    system: TicketSystem, at_call: int
) -> None:
    system.before[("GetTicketSnapshot", at_call)] = lambda: system.reassign(
        ("user-other", OWNER_NAME)
    )
    not_written(system, "done_expected_changed")


def test_a_move_to_paused_is_refused(system: TicketSystem) -> None:
    system.person_moves("st-paused")
    not_written(system, "done_expected_changed")


def test_an_assignee_missing_from_the_answer_is_unread(system: TicketSystem) -> None:
    system.spoil[("GetTicketSnapshot", 2)] = edit(
        lambda body: body["data"]["issue"].pop("assignee")
    )
    not_written(system, "done_expected_unread")


# -- the two decisions, over the writer's own entry --------------------------------
def answer_text(**issue: Any) -> str:
    record: dict[str, Any] = {
        "id": ISSUE_ID,
        "state": {"id": "st-review"},
        "assignee": {"id": OWNER_ID},
    }
    record.update(issue)
    return json.dumps({"data": {"issue": record}})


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
    assert len(calls) == 7, calls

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


@pytest.mark.parametrize("missing", ["issue_id", "state_id", "assignee_id"])
def test_all_three_keys_of_expected_are_required(missing: str) -> None:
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
    }


def test_an_ordinary_answer_carries_no_new_word(system: TicketSystem) -> None:
    result = writer().handle(request(expected=None))
    assert "guarded_answer" not in result.model_dump(mode="json")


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
