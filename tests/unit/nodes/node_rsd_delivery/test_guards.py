# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared edges with written-out targets, evidence guards, work selection and hostile input."""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.rsd_delivery.model_rsd_delivery_orchestrator_request import (
    ModelRsdDeliveryOrchestratorRequest,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import (
    ModelReadingAccepted,
    ModelRsdDeliveryReducerRequest,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_result import (
    ModelRsdDeliveryReducerResult,
)
from omnimarket.nodes.node_rsd_delivery_orchestrator.handlers import (
    handler_rsd_delivery_orchestrator as orchestrator_module,
)
from omnimarket.nodes.node_rsd_delivery_orchestrator.handlers.handler_rsd_delivery_orchestrator import (
    check_plan,
    choose_work,
    load_delivery_plan,
)
from omnimarket.nodes.node_rsd_delivery_reducer import (
    HandlerRsdDeliveryReducer,
    load_delivery_machine,
)

from .support import load, project

pytestmark = pytest.mark.unit

A, B, C = "a" * 40, "b" * 40, "c" * 40
CORRELATION = "09826cd3-3353-4b9a-a816-ab1b8ae47047"
JOB = ["uv", "run", "pytest"]
D, E = "d" * 40, "e" * 40
# The writer of the head every synthetic chain starts with.
WRITERS: dict[str, Any] = {"head_writers": ["writer"]}
# A synthetic chain is its own whole history, and says so.
COMPLETE: dict[str, Any] = {
    "repair_history": "from_start",
    "history_source": "synthetic chain built by this test",
}


def fold(rows: list[dict[str, Any]], **overrides: Any) -> ModelRsdDeliveryReducerResult:
    """Chain the rows as one change; each row may override any event field."""
    events: list[dict[str, Any]] = []
    head = A
    for i, row in enumerate(rows):
        events.append(
            {
                "correlation_id": CORRELATION,
                "subject": "example/project#2/EX-2",
                "event_id": str(i),
                "parent": str(i - 1) if i else None,
                "observed_at": f"2026-01-02T00:{i:02d}:00Z",
                "head_sha": head,
                "actor": "ci",
                "source": f"fixture://{i}",
                "reason": "synthetic event",
                **row,
            }
        )
        head = row.get("new_head", head)
    data: dict[str, Any] = {
        "evidence_mode": "simulation",
        "repo": "example/project",
        "ticket": "EX-2",
        "pr": 2,
        "head_sha": A,
        "command_prefix": ["uv", "run"],
        "declared_command": JOB,
        "contract_source": "fixture://contract",
        "repair_limit": 3,
        "correlation_id": CORRELATION,
        "independent_reader": "reader",
        "events": events,
        **WRITERS,
        **COMPLETE,
    }
    data.update(overrides)
    return HandlerRsdDeliveryReducer().handle(
        ModelRsdDeliveryReducerRequest.model_validate_json(json.dumps(data))
    )


RED = {"kind": "check_red", "failed_check": "lint"}
PENDING = {"kind": "check_pending"}
GREEN = {"kind": "check_green", "passed": 1, "required": 1, "complete": True}
NEW_B = {"kind": "head_replaced", "new_head": B, "actor": "writer"}
MERGED = {"kind": "merged", "merge_sha": C}
ADOPTED = {"kind": "adopted", "merge_sha": C, "worker": "one", "actor": "rollout"}
LOST = {**ADOPTED, "kind": "adoption_lost"}
ROLLOUT_FAILED = {**ADOPTED, "kind": "rollout_failed"}
READING_MISSING = {"kind": "reading_missing"}
READING_REFUSED = {
    "kind": "reading_refused",
    "reader": "reader",
    "reason": "no proof of a reading at this head",
}
READ_A = {
    "kind": "reading_accepted",
    "reader": "reader",
    "accepted_head": A,
    "proof_head": A,
}
READ_B = {
    "kind": "reading_accepted",
    "reader": "reader",
    "accepted_head": B,
    "proof_head": B,
}
CLOSED = {"kind": "closed"}
HANDOFF = {
    "kind": "handoff_verified",
    "merge_sha": C,
    "worker": "one",
    "actor": "reader",
    "job_id": "job-1",
    "real_job": True,
    "started_at": "2026-01-02T00:02:30Z",
    "command": JOB,
    "verdict": "READY",
    "control_failed": True,
}
FAILED = {**HANDOFF, "kind": "handoff_failed", "verdict": "BLOCKED"}
INCONCLUSIVE = {**HANDOFF, "kind": "handoff_inconclusive", "control_failed": False}
# Adoption is the event at minute 2 of this chain and the receipt at minute 3.
SHORT = [GREEN, MERGED, ADOPTED]

# Every edge of the machine with its target state written out here, in the
# order the contract declares them: the contract is what is judged, not the
# source of its own expectation.
EDGE_TABLE: dict[tuple[str, str], tuple[list[dict[str, Any]], str]] = {
    ("awaiting_checks", "check_pending"): ([PENDING], "awaiting_checks"),
    ("awaiting_checks", "check_red"): ([RED], "repair_needed"),
    ("awaiting_checks", "check_green"): ([READ_A, GREEN], "awaiting_merge"),
    ("awaiting_checks", "check_green_unread"): ([GREEN], "awaiting_reader"),
    ("awaiting_checks", "check_green_refused"): (
        [READING_REFUSED, PENDING, GREEN],
        "repair_needed",
    ),
    ("awaiting_checks", "head_replaced"): ([NEW_B], "awaiting_checks"),
    ("awaiting_checks", "reading_missing"): ([READING_MISSING], "awaiting_reader"),
    ("awaiting_checks", "reading_refused"): ([READING_REFUSED], "repair_needed"),
    ("awaiting_checks", "reading_accepted"): ([READ_A], "awaiting_checks"),
    ("awaiting_checks", "merged"): ([MERGED], "awaiting_adoption"),
    ("awaiting_checks", "closed"): ([CLOSED], "closed"),
    ("repair_needed", "check_red"): ([RED, RED], "repair_needed"),
    ("repair_needed", "check_pending"): ([RED, PENDING], "awaiting_checks"),
    ("repair_needed", "check_green"): ([READ_A, RED, GREEN], "awaiting_merge"),
    ("repair_needed", "check_green_unread"): ([RED, GREEN], "awaiting_reader"),
    ("repair_needed", "check_green_refused"): (
        [RED, READING_REFUSED, GREEN],
        "repair_needed",
    ),
    ("repair_needed", "head_replaced"): ([RED, NEW_B], "awaiting_checks"),
    ("repair_needed", "reading_missing"): ([RED, READING_MISSING], "awaiting_reader"),
    ("repair_needed", "reading_refused"): ([RED, READING_REFUSED], "repair_needed"),
    ("repair_needed", "reading_accepted"): ([RED, READ_A], "awaiting_checks"),
    ("repair_needed", "merged"): ([RED, MERGED], "awaiting_adoption"),
    ("repair_needed", "closed"): ([RED, CLOSED], "closed"),
    ("awaiting_merge", "check_green"): ([READ_A, GREEN, GREEN], "awaiting_merge"),
    ("awaiting_merge", "check_red"): ([READ_A, GREEN, RED], "repair_needed"),
    ("awaiting_merge", "check_pending"): ([READ_A, GREEN, PENDING], "awaiting_checks"),
    ("awaiting_merge", "check_green_unread"): (
        [READ_A, GREEN, NEW_B, GREEN],
        "awaiting_reader",
    ),
    ("awaiting_merge", "check_green_refused"): (
        [READ_A, GREEN, NEW_B, READING_REFUSED, GREEN],
        "repair_needed",
    ),
    ("awaiting_merge", "head_replaced"): ([READ_A, GREEN, NEW_B], "awaiting_checks"),
    ("awaiting_merge", "reading_missing"): (
        [READ_A, GREEN, READING_MISSING],
        "awaiting_reader",
    ),
    ("awaiting_merge", "reading_refused"): (
        [READ_A, GREEN, READING_REFUSED],
        "repair_needed",
    ),
    ("awaiting_merge", "reading_accepted"): (
        [READ_A, GREEN, READ_A],
        "awaiting_merge",
    ),
    ("awaiting_merge", "merged"): ([READ_A, GREEN, MERGED], "awaiting_adoption"),
    ("awaiting_merge", "closed"): ([READ_A, GREEN, CLOSED], "closed"),
    ("awaiting_reader", "check_green"): ([GREEN, READ_A, GREEN], "awaiting_merge"),
    ("awaiting_reader", "check_red"): ([GREEN, RED], "repair_needed"),
    ("awaiting_reader", "check_pending"): ([GREEN, PENDING], "awaiting_checks"),
    ("awaiting_reader", "check_green_unread"): ([GREEN, GREEN], "awaiting_reader"),
    ("awaiting_reader", "check_green_refused"): (
        [READING_REFUSED, READING_MISSING, GREEN],
        "repair_needed",
    ),
    ("awaiting_reader", "head_replaced"): ([GREEN, NEW_B], "awaiting_checks"),
    ("awaiting_reader", "reading_missing"): (
        [GREEN, READING_MISSING],
        "awaiting_reader",
    ),
    ("awaiting_reader", "reading_refused"): ([GREEN, READING_REFUSED], "repair_needed"),
    ("awaiting_reader", "reading_accepted"): ([GREEN, READ_A], "awaiting_checks"),
    ("awaiting_reader", "merged"): ([GREEN, MERGED], "awaiting_adoption"),
    ("awaiting_reader", "closed"): ([GREEN, CLOSED], "closed"),
    ("awaiting_adoption", "adopted"): ([GREEN, MERGED, ADOPTED], "awaiting_handoff"),
    ("awaiting_adoption", "merged"): ([GREEN, MERGED, MERGED], "awaiting_adoption"),
    ("awaiting_adoption", "rollout_failed"): (
        [GREEN, MERGED, ROLLOUT_FAILED],
        "stopped",
    ),
    ("awaiting_handoff", "adopted"): ([*SHORT, ADOPTED], "awaiting_handoff"),
    ("awaiting_handoff", "adoption_lost"): ([*SHORT, LOST], "awaiting_adoption"),
    ("awaiting_handoff", "handoff_verified"): ([*SHORT, HANDOFF], "verified"),
    ("awaiting_handoff", "handoff_failed"): ([*SHORT, FAILED], "stopped"),
    ("awaiting_handoff", "handoff_inconclusive"): (
        [*SHORT, INCONCLUSIVE],
        "awaiting_handoff",
    ),
    ("awaiting_handoff", "merged"): (
        [GREEN, MERGED, ADOPTED, MERGED],
        "awaiting_handoff",
    ),
    ("awaiting_handoff", "rollout_failed"): ([*SHORT, ROLLOUT_FAILED], "stopped"),
}


# Declared edges the reading invariant of their state keeps from firing:
# awaiting_merge only ever holds an accepted reading (its check_green entries
# need one), and awaiting_reader never an accepted one, so an unread or refused
# green cannot fire in awaiting_merge and a green in awaiting_reader is never the
# merging one. Their targets are judged by the written-table comparison below.
GUARDED_EDGES = {
    ("awaiting_merge", "check_green_unread"),
    ("awaiting_merge", "check_green_refused"),
    ("awaiting_reader", "check_green"),
}


def test_every_declared_edge_has_a_case() -> None:
    machine = load_delivery_machine()
    declared = {(t.from_state, t.trigger): t.to_state for t in machine.transitions}
    assert set(EDGE_TABLE) == set(declared)
    assert len(EDGE_TABLE) == len(machine.transitions) == 54
    assert len(machine.states) == 9
    wrong = {
        edge: (written, declared[edge])
        for edge, (_, written) in EDGE_TABLE.items()
        if declared[edge] != written
    }
    assert not wrong, f"contract target differs from the written table: {wrong}"


@pytest.mark.parametrize("edge", sorted(EDGE_TABLE), ids="-".join)
def test_declared_edge(edge: tuple[str, str]) -> None:
    machine = load_delivery_machine()
    declared = {(t.from_state, t.trigger): t.to_state for t in machine.transitions}
    rows, target = EDGE_TABLE[edge]
    assert declared[edge] == target
    if edge in GUARDED_EDGES:
        # The state's reading invariant keeps this trigger from firing: hold
        # the state and show the green fires under its real trigger instead.
        if edge[0] == "awaiting_merge":
            assert fold([READ_A, GREEN, GREEN]).state == "awaiting_merge"
        else:
            assert fold([GREEN, GREEN]).state == "awaiting_reader"
        return
    result = fold(rows)
    last = result.path[-1]
    assert (last.before, last.trigger, last.after) == (*edge, target)
    assert result.state == target
    assert result.terminal is (target in ("verified", "stopped", "closed"))


def test_the_green_checks_need_an_accepted_reading() -> None:
    """A green check cannot clear a missing or refused reading on its own."""
    assert fold([GREEN]).state == "awaiting_reader"
    assert fold([GREEN]).path[-1].trigger == "check_green_unread"
    assert fold([GREEN, READ_A, GREEN]).state == "awaiting_merge"
    assert fold([READING_REFUSED, GREEN]).state == "repair_needed"
    assert fold([READING_REFUSED, GREEN]).path[-1].trigger == "check_green_refused"


def test_reading_missing_then_pending_then_green_still_waits() -> None:
    result = fold([READING_MISSING, PENDING, GREEN])
    assert result.state == "awaiting_reader"
    assert fold([READING_MISSING, PENDING]).state == "awaiting_checks"


def test_reading_refused_records_its_cause_and_one_repair() -> None:
    result = fold([READING_REFUSED])
    assert result.state == "repair_needed"
    assert result.failed_check == "no proof of a reading at this head"
    after = fold([READING_REFUSED, {**NEW_B}])
    assert after.repairs == 1
    assert after.failed_check is None
    assert after.state == "awaiting_checks"


def test_reading_accepted_only_at_the_present_head() -> None:
    with pytest.raises(ValueError, match="present head"):
        fold([NEW_B, {**READ_B, "accepted_head": A, "proof_head": A}])
    with pytest.raises(ValueError, match="present head"):
        fold([{**READ_A, "proof_head": B}])
    with pytest.raises(ValueError, match="other than the independent reader"):
        fold([{**READ_A, "reader": "other"}])


def test_check_reading_refuses_a_reader_who_authored_the_head() -> None:
    from omnimarket.nodes.node_rsd_delivery_reducer.handlers.handler_rsd_delivery_reducer import (
        check_reading,
    )

    accepted = ModelReadingAccepted.model_validate_json(
        json.dumps(
            {
                "kind": "reading_accepted",
                "reader": "reader",
                "accepted_head": B,
                "proof_head": B,
                "subject": "example/project#2/EX-2",
                "event_id": "r",
                "parent": None,
                "correlation_id": CORRELATION,
                "observed_at": "2026-01-02T00:00:00Z",
                "head_sha": B,
                "source": "fixture://r",
                "actor": "reader",
                "reason": "reading accepted",
            }
        )
    )
    request = ModelRsdDeliveryReducerRequest.model_validate_json(
        json.dumps(
            {
                "correlation_id": CORRELATION,
                "evidence_mode": "simulation",
                "repo": "example/project",
                "ticket": "EX-2",
                "pr": 2,
                "head_sha": A,
                "command_prefix": ["uv", "run"],
                "declared_command": JOB,
                "contract_source": "fixture://contract",
                "repair_limit": 3,
                "independent_reader": "reader",
                **WRITERS,
            }
        )
    )
    with pytest.raises(ValueError, match="authored"):
        check_reading(accepted, request, "reader", B, "reader")
    check_reading(accepted, request, "reader", B, "writer")


def test_handoff_declares_against_the_request_not_itself() -> None:
    with pytest.raises(ValueError, match="differs"):
        fold([*SHORT, {**HANDOFF, "command": ["uv", "run", "true"]}])
    with pytest.raises(ValueError, match="validation error"):
        fold([*SHORT, {**HANDOFF, "declared_command": ["uv", "run", "true"]}])
    with pytest.raises(ValueError, match="longer than the command prefix"):
        fold([*SHORT, HANDOFF], declared_command=["uv", "run"])


def test_the_declared_command_must_exercise_the_prefix() -> None:
    # The first token matches the prefix's first token: only comparing the
    # whole leading run refuses this one.
    declared = ["uv", "test", "pytest"]
    with pytest.raises(ValueError, match="required command"):
        fold(
            [*SHORT, {**HANDOFF, "command": declared}],
            declared_command=declared,
        )


def test_the_reader_cannot_be_the_adopted_worker() -> None:
    with pytest.raises(ValueError, match="independent evidence"):
        fold(
            [
                GREEN,
                MERGED,
                {**ADOPTED, "worker": "reader"},
                {**HANDOFF, "worker": "reader"},
            ]
        )


def test_a_handoff_that_failed_only_in_its_control_is_inconclusive() -> None:
    with pytest.raises(ValueError, match="never handoff_failed"):
        fold([*SHORT, {**FAILED, "verdict": "READY", "control_failed": False}])
    with pytest.raises(ValueError, match="disagrees"):
        fold([*SHORT, {**INCONCLUSIVE, "verdict": "BLOCKED", "control_failed": True}])
    assert fold([*SHORT, INCONCLUSIVE]).state == "awaiting_handoff"


def test_repeated_merged_of_the_same_revision_changes_nothing() -> None:
    result = fold([GREEN, MERGED, MERGED])
    assert result.state == "awaiting_adoption"
    assert fold([GREEN, MERGED, MERGED, ADOPTED]).state == "awaiting_handoff"
    with pytest.raises(ValueError, match="merge revision changed"):
        fold([GREEN, MERGED, {**MERGED, "merge_sha": B}])


def test_repeated_adoption_keeps_the_first_adoption_time() -> None:
    """A second look is no second adoption: the first arming stays, so a job
    started between the two adoptions is still inside the window."""
    result = fold([*SHORT, ADOPTED, {**HANDOFF, "started_at": "2026-01-02T00:02:45Z"}])
    assert result.state == "verified"


def test_the_handoff_actor_is_compared_without_letter_case() -> None:
    assert fold([*SHORT, {**HANDOFF, "actor": "READER"}]).state == "verified"


def test_no_repair_limit_of_its_own() -> None:
    rows: list[dict[str, Any]] = []
    for new in (B, C, D, E):
        rows += [RED, {"kind": "head_replaced", "new_head": new, "actor": "writer"}]
    result = fold(rows)
    assert result.state == "awaiting_checks"
    assert result.repairs == 4
    assert fold([*rows, RED]).state == "repair_needed"


def test_a_rerun_is_not_a_repair() -> None:
    result = fold([RED, PENDING, NEW_B])
    assert result.repairs == 0
    assert result.failed_check is None
    assert fold([RED, GREEN, READ_A]).failed_check is None
    assert fold([RED]).failed_check == "lint"
    assert fold([RED, NEW_B]).failed_check is None


def test_empty_history_waits() -> None:
    result = fold([])
    assert result.state == "awaiting_checks"
    assert result.path == ()
    assert result.observed_at is None
    assert result.accepts == (
        "check_pending",
        "check_red",
        "check_green",
        "check_green_unread",
        "check_green_refused",
        "head_replaced",
        "reading_missing",
        "reading_refused",
        "reading_accepted",
        "merged",
        "closed",
    )


def test_identical_event_twice_counts_once() -> None:
    row = {
        **RED,
        "event_id": "x",
        "parent": None,
        "source": "fixture://x",
        "observed_at": "2026-01-02T00:00:00Z",
    }
    assert len(fold([row, row]).path) == 1


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            [{**RED, "correlation_id": "0" * 8 + "-0000-4000-8000-" + "0" * 12}],
            "another repair",
        ),
        ([{**RED, "subject": "example/project#3/EX-2"}], "another repair"),
        (
            [
                {**RED, "event_id": "x"},
                {**RED, "event_id": "x", "failed_check": "typecheck"},
            ],
            "conflicting",
        ),
        ([{**RED, "parent": "missing"}], "gap or out-of-order"),
        ([RED, {**PENDING, "parent": "missing"}], "gap or out-of-order"),
        (
            [RED, {**PENDING, "observed_at": "2026-01-01T00:00:00Z"}],
            "gap or out-of-order",
        ),
        ([{**RED, "head_sha": B}], "another revision"),
        ([HANDOFF], "unexpected event"),
        ([ADOPTED], "unexpected event"),
        ([GREEN, MERGED, GREEN], "unexpected event"),
        ([*SHORT, CLOSED], "unexpected event"),
        ([CLOSED, PENDING], "unexpected event"),
        ([GREEN, MERGED, READ_B], "unexpected event"),
        ([{**NEW_B, "actor": "Reader"}], "independent reader"),
        ([GREEN, MERGED, {**ADOPTED, "actor": "READER"}], "independent reader"),
        ([GREEN, MERGED, {**ADOPTED, "merge_sha": B}], "another merge"),
        ([NEW_B, {**NEW_B, "new_head": A}], "fresh revision"),
        (
            [NEW_B, {**NEW_B, "new_head": C}, {**NEW_B, "new_head": B}],
            "fresh revision",
        ),
        ([*SHORT, {**ROLLOUT_FAILED, "worker": "two"}], "different worker"),
        ([*SHORT, {**HANDOFF, "started_at": "2026-01-02T00:02:00Z"}], "job must start"),
        ([*SHORT, {**HANDOFF, "started_at": "2026-01-02T00:03:01Z"}], "job must start"),
        ([*SHORT, {**HANDOFF, "actor": "writer"}], "independent evidence"),
        ([*SHORT, {**HANDOFF, "worker": "two"}], "independent evidence"),
        ([*SHORT, {**HANDOFF, "real_job": False}], "independent evidence"),
        ([*SHORT, {**HANDOFF, "command": [*JOB, "-x"]}], "differs"),
        ([*SHORT, {**HANDOFF, "control_failed": False}], "disagrees"),
        ([*SHORT, {**HANDOFF, "verdict": "BLOCKED"}], "disagrees"),
        ([*SHORT, {**FAILED, "verdict": "READY"}], "disagrees"),
        ([{**GREEN, "required": 2}], "incomplete"),
        ([{**GREEN, "complete": False}], "incomplete"),
    ],
)
def test_bad_evidence_is_refused(rows: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        fold(rows)


@pytest.mark.parametrize(
    "row",
    [
        {"kind": "check_red"},
        {**RED, "failed_check": "  "},
        {**RED, "actor": ""},
        {**RED, "head_sha": "abc"},
        {**RED, "observed_at": "2026-01-02T00:00:00"},
        {**RED, "kind": "unknown"},
        {**RED, "extra": 1},
        {"kind": "reading_accepted", "reader": "reader"},
        {**READING_REFUSED, "reader": "  "},
        {**HANDOFF, "command": []},
    ],
)
def test_malformed_event_is_refused(row: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        fold([row])


def test_required_request_fields_have_no_default() -> None:
    base = json.loads(
        json.dumps(
            {
                "evidence_mode": "simulation",
                "repo": "example/project",
                "ticket": "EX-2",
                "pr": 2,
                "head_sha": A,
                "command_prefix": ["uv", "run"],
                "declared_command": JOB,
                "contract_source": "fixture://contract",
                "repair_limit": 3,
                "correlation_id": CORRELATION,
                "independent_reader": "reader",
                "events": [],
                **WRITERS,
            }
        )
    )
    for field in ("declared_command", "contract_source", "repair_limit"):
        broken = copy.deepcopy(base)
        del broken[field]
        with pytest.raises(ValueError, match="validation error"):
            ModelRsdDeliveryReducerRequest.model_validate(broken)
    for limit in (0, -1):
        broken = copy.deepcopy(base)
        broken["repair_limit"] = limit
        with pytest.raises(ValueError, match="validation error"):
            ModelRsdDeliveryReducerRequest.model_validate(broken)


def test_long_history_replays() -> None:
    rows = [PENDING] * 59
    assert len(fold(rows).path) == 59
    assert fold(rows) == fold(rows)


def case(events: int = 6) -> dict[str, Any]:
    data = load("verified")
    data["delivery"]["events"] = data["delivery"]["events"][:events]
    data["work"] = {
        "actor": "reader",
        "lab_hold": True,
        "assignments": [
            {
                "owner": "reader",
                "ticket": "EX-2",
                "rank": 2,
                "step": "Resolve the explicit review.",
                "state": "ready",
                "needs_lab": False,
                "message_id": "10000000-0000-4000-8000-000000000001",
            }
        ],
    }
    return data


def test_wait_then_resume_then_close() -> None:
    data = case(6)
    data["work"]["job_available"] = "synthetic-job-1"
    step = project(data).work_decision
    assert step
    assert step.mode == "independent"
    assert step.ticket == "EX-2"
    data["work"]["lab_hold"] = False
    result = project(data)
    step = result.work_decision
    assert step
    assert step.mode == "primary"
    assert step.key == f"{result.action_key}/synthetic-job-1"
    del data["work"]["job_available"]
    step = project(data).work_decision
    assert step
    assert step.mode == "independent"
    data["delivery"] = load("verified")["delivery"]
    step = project(data).work_decision
    assert step
    assert step.mode == "complete"


def test_stopped_change_asks_for_intervention() -> None:
    data = case(6)
    events = data["delivery"]["events"]
    events.append(
        {
            **events[-1],
            "event_id": "stop",
            "parent": events[-1]["event_id"],
            "kind": "rollout_failed",
        }
    )
    result = project(data)
    step = result.work_decision
    assert result.state == "stopped"
    assert result.next_action is None
    assert step
    assert step.mode == "intervene"


def test_closed_change_has_no_next_action() -> None:
    data = case(1)
    events = data["delivery"]["events"]
    last = events[-1]
    events.append(
        {
            "kind": "closed",
            "subject": last["subject"],
            "event_id": "close",
            "parent": last["event_id"],
            "correlation_id": last["correlation_id"],
            "observed_at": "2026-01-01T00:01:00Z",
            "head_sha": last["head_sha"],
            "source": "fixture://close",
            "actor": "land",
            "reason": "closed without a merge",
        }
    )
    result = project(data)
    assert result.state == "closed"
    assert result.terminal
    assert result.next_action is None
    step = result.work_decision
    assert step
    assert step.mode == "intervene"


@pytest.mark.parametrize(
    "update",
    [
        {"state": "finished"},
        {"state": "blocked"},
        {"needs_lab": True},
        {"owner": "other"},
        {"ticket": "ex-1"},
        {"rank": 9},
    ],
)
def test_ineligible_assignment_is_not_taken(update: dict[str, object]) -> None:
    data = case()
    data["work"]["assignments"][0].update(update)
    step = project(data).work_decision
    assert step
    assert step.mode == "seek_assignment"


def test_active_assignment_with_an_unknown_rank_is_refused_by_name() -> None:
    data = case()
    data["work"]["assignments"][0].update({"state": "active", "rank": 9})
    with pytest.raises(ValueError, match="outside the priority list"):
        project(data)


def test_owner_and_actor_are_compared_without_letter_case() -> None:
    data = case()
    data["work"]["actor"] = "READER"
    step = project(data).work_decision
    assert step
    assert step.mode == "independent"
    assert step.ticket == "EX-2"


def test_rank_order_follows_the_priority_list_not_the_number() -> None:
    real = orchestrator_module.node_contract

    def reordered(node: str) -> dict[str, Any]:
        document = real(node)
        if node == "node_rsd_delivery_orchestrator":
            document["work_policy"]["priority"] = [2, 1, 3, 4]
        return document

    data = case()
    rows = data["work"]["assignments"]
    rows.append(
        {
            **rows[0],
            "ticket": "EX-3",
            "rank": 1,
            "message_id": "10000000-0000-4000-8000-000000000002",
        }
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(orchestrator_module, "node_contract", reordered)
        step = project(data).work_decision
    assert step
    assert step.ticket == "EX-2"


def test_active_wins_then_rank() -> None:
    data = case()
    rows = data["work"]["assignments"]
    rows.append(
        {
            **rows[0],
            "ticket": "EX-3",
            "rank": 1,
            "message_id": "10000000-0000-4000-8000-000000000002",
        }
    )
    step = project(data).work_decision
    assert step
    assert step.ticket == "EX-3"
    rows[0]["state"] = "active"
    step = project(data).work_decision
    assert step
    assert step.ticket == "EX-2"
    rows[1]["state"] = "active"
    with pytest.raises(ValueError, match="multiple active"):
        project(data)
    rows[1]["state"] = "ready"
    rows[1]["message_id"] = rows[0]["message_id"]
    with pytest.raises(ValueError, match="duplicate assignment"):
        project(data)


def test_one_key_per_wait() -> None:
    data = case(1)
    events = data["delivery"]["events"]
    key = project(data).action_key
    events.append({**events[0], "event_id": "extra", "parent": events[0]["event_id"]})
    assert key == project(data).action_key
    events[-1]["failed_check"] = "typecheck"
    assert key != project(data).action_key


def test_seek_key_changes_only_after_a_completed_assignment() -> None:
    data = case()
    row = data["work"]["assignments"][0]
    row["state"] = "finished"
    first = project(data).work_decision
    data["work"]["last_completed"] = row["message_id"]
    row["state"] = "ready"
    new = project(data).work_decision
    assert first
    assert new
    assert first.mode == new.mode == "seek_assignment"
    assert first.key != new.key
    assert len(new.key.encode()) <= 128


def repair_history(data: dict[str, Any], count: int) -> dict[str, Any]:
    """Append count red-check repairs to the recorded repair example."""
    events = data["delivery"]["events"]
    head = events[-1]["head_sha"]
    for i in range(count):
        events.append(
            {
                "correlation_id": events[-1]["correlation_id"],
                "subject": events[-1]["subject"],
                "event_id": f"repair-{i}",
                "parent": events[-1]["event_id"],
                "observed_at": f"2026-12-30T0{i + 1}:00:00-05:00",
                "head_sha": head,
                "actor": "writer",
                "source": "fixture://repair",
                "reason": "synthetic event",
                "kind": "check_red",
                "failed_check": "CI Summary",
            }
        )
        new = chr(ord("d") + i) * 40
        events.append(
            {
                "correlation_id": events[-1]["correlation_id"],
                "subject": events[-1]["subject"],
                "event_id": f"repair-head-{i}",
                "parent": events[-1]["event_id"],
                "observed_at": f"2026-12-30T0{i + 1}:30:00-05:00",
                "head_sha": head,
                "actor": "writer",
                "source": "fixture://repair",
                "reason": "synthetic event",
                "kind": "head_replaced",
                "new_head": new,
            }
        )
        head = new
    if count:
        events.append(
            {
                "correlation_id": events[-1]["correlation_id"],
                "subject": events[-1]["subject"],
                "event_id": "repair-final",
                "parent": events[-1]["event_id"],
                "observed_at": "2026-12-30T09:00:00-05:00",
                "head_sha": head,
                "actor": "ci",
                "source": "fixture://repair",
                "reason": "synthetic event",
                "kind": "check_red",
                "failed_check": "CI Summary",
            }
        )
    return data


def test_the_repair_limit_answers_diagnose_through_the_orchestrator() -> None:
    data = repair_history(load("repair"), 0)
    result = project(data)
    assert result.repairs == 0
    assert result.next_action
    assert result.next_action.command == "repair_current_failure"
    step = result.work_decision
    assert step
    assert step.mode == "primary"

    data = repair_history(load("repair"), 2)
    result = project(data)
    assert result.repairs == 2
    assert result.next_action
    assert result.next_action.command == "diagnose_cause"
    assert result.next_action.owner == "Claude"
    step = result.work_decision
    assert step
    assert step.mode == "primary"
    assert step.step == result.next_action.description


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["owners"].pop("ci_owner"), "role assignments"),
        (lambda d: d["owners"].update(extra_owner="x"), "role assignments"),
        (lambda d: d["owners"].update(repair_owner="Reader"), "cannot be the repair"),
        (lambda d: d["owners"].update(rollout_owner="reader"), "cannot be the repair"),
        (lambda d: d["owners"].update(independent_reader="x"), "already assigned"),
        (lambda d: d.pop("delivery"), "delivery"),
        (lambda d: d["delivery"]["events"].pop(2), "gap or out-of-order"),
    ],
)
def test_orchestrator_refuses(change: Any, message: str) -> None:
    data = load("verified")
    change(data)
    with pytest.raises(ValueError, match=message):
        project(data)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda p: p["next_actions"].pop("repair_needed"), "one action"),
        (lambda p: p["work_policy"]["resume_on"].pop("repair_needed"), "resume"),
        (lambda p: p["work_policy"]["requires_lab"].append("verified"), "resume"),
        (lambda p: p["work_policy"].update(priority=[]), "priority"),
        (lambda p: p["work_policy"].update(priority=[1, 1]), "priority"),
        (lambda p: p.pop("repair_policy"), "repair.policy"),
        (lambda p: p["repair_policy"].pop("at_limit"), "at_limit"),
        (
            lambda p: p["repair_policy"]["at_limit"].update(owner="nobody"),
            "repair policy",
        ),
        (
            lambda p: p["repair_policy"]["at_unknown_history"].update(owner="nobody"),
            "repair policy",
        ),
    ],
)
def test_incomplete_plan_is_refused(change: Any, message: str) -> None:
    plan = load_delivery_plan()
    raw = copy.deepcopy(plan.model_dump())
    change(raw)
    with pytest.raises(ValueError, match=message):
        check_plan(type(plan).model_validate(raw))


def plant_coordination(
    monkeypatch: pytest.MonkeyPatch, edit: Callable[[dict[str, Any]], object]
) -> None:
    real = orchestrator_module.node_contract

    def planted(node: str) -> dict[str, Any]:
        document = real(node)
        edit(document["workflow_coordination"])
        return document

    monkeypatch.setattr(orchestrator_module, "node_contract", planted)


def step_of(coordination: dict[str, Any]) -> dict[str, Any]:
    step: dict[str, Any] = coordination["workflow_definition"]["execution_graph"][
        "nodes"
    ][0]
    return step


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda c: step_of(c)["step_config"].update(operation="other"),
            "reduce_rsd_delivery",
        ),
        (
            lambda c: step_of(c)["step_config"].update(node="other"),
            "node_rsd_delivery_reducer",
        ),
        (
            lambda c: step_of(c).update(node_type="COMPUTE_GENERIC"),
            "one root reducer",
        ),
        (lambda c: c.pop("workflow_definition"), "missing graph"),
    ],
)
def test_wrong_step_declaration_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    edit: Callable[[dict[str, Any]], object],
    message: str,
) -> None:
    plant_coordination(monkeypatch, edit)
    with pytest.raises(ValueError, match=message):
        load_delivery_plan()


def test_open_change_without_an_action_is_refused() -> None:
    data = case()
    result = project(data)
    window = ModelRsdDeliveryOrchestratorRequest.model_validate_json(
        json.dumps(data)
    ).work
    assert window is not None
    with pytest.raises(ValueError, match="missing action"):
        choose_work(load_delivery_plan().work_policy, window, result, None, None)


REDUCER_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_rsd_delivery_reducer"
    / "contract.yaml"
)


def test_the_reducer_publishes_nothing_on_the_bus() -> None:
    """The reducer's answer is a projection for its in-process caller: the
    contract maps no returned class to a topic, so the runtime's own publish
    decision publishes nothing."""
    from omnibase_infra.runtime.event_bus_subcontract_wiring import (
        load_published_events_map,
    )

    document = yaml.safe_load(REDUCER_CONTRACT.read_text(encoding="utf-8"))
    assert document["event_bus"]["publish_topics"] == []
    assert load_published_events_map(REDUCER_CONTRACT) == {}
