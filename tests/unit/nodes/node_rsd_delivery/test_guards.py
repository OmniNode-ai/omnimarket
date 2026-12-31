# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared edges, evidence guards, work selection and hostile caller input."""

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from omnimarket.models.rsd_delivery.model_rsd_delivery_orchestrator_request import (
    ModelRsdDeliveryOrchestratorRequest,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import (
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


def fold(rows: list[dict[str, Any]]) -> ModelRsdDeliveryReducerResult:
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
    data = {
        "evidence_mode": "simulation",
        "repo": "example/project",
        "ticket": "EX-2",
        "pr": 2,
        "head_sha": A,
        "command_prefix": ["uv", "run"],
        "correlation_id": CORRELATION,
        "independent_reader": "reader",
        "events": events,
    }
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
HANDOFF = {
    "kind": "handoff_verified",
    "merge_sha": C,
    "worker": "one",
    "actor": "reader",
    "job_id": "job-1",
    "real_job": True,
    "started_at": "2026-01-02T00:02:30Z",
    "contract_source": "fixture://contract",
    "declared_command": JOB,
    "command": JOB,
    "verdict": "READY",
    "control_failed": True,
}
FAILED = {**HANDOFF, "kind": "handoff_failed", "verdict": "BLOCKED"}
TO_HANDOFF = [RED, NEW_B, GREEN, MERGED, ADOPTED]
# Adoption is the event at minute 2 of this chain and the receipt at minute 3.
SHORT = [GREEN, MERGED, ADOPTED]

EDGES: dict[tuple[str, str], list[dict[str, Any]]] = {
    ("awaiting_checks", "check_pending"): [PENDING],
    ("awaiting_checks", "check_red"): [RED],
    ("awaiting_checks", "check_green"): [GREEN],
    ("awaiting_checks", "head_replaced"): [NEW_B],
    ("repair_needed", "check_red"): [RED, RED],
    ("repair_needed", "check_pending"): [RED, PENDING],
    ("repair_needed", "check_green"): [RED, GREEN],
    ("repair_needed", "head_replaced"): [RED, NEW_B],
    ("awaiting_merge", "check_green"): [GREEN, GREEN],
    ("awaiting_merge", "check_red"): [GREEN, RED],
    ("awaiting_merge", "check_pending"): [GREEN, PENDING],
    ("awaiting_merge", "head_replaced"): [GREEN, NEW_B],
    ("awaiting_merge", "merged"): [GREEN, MERGED],
    ("awaiting_adoption", "adopted"): SHORT,
    ("awaiting_adoption", "rollout_failed"): [GREEN, MERGED, ROLLOUT_FAILED],
    ("awaiting_handoff", "adoption_lost"): [*SHORT, LOST],
    ("awaiting_handoff", "rollout_failed"): [*SHORT, ROLLOUT_FAILED],
    ("awaiting_handoff", "handoff_verified"): [*SHORT, HANDOFF],
    ("awaiting_handoff", "handoff_failed"): [*SHORT, FAILED],
}


def test_every_declared_edge_has_a_case() -> None:
    machine = load_delivery_machine()
    assert set(EDGES) == {(t.from_state, t.trigger) for t in machine.transitions}
    assert len(EDGES) == len(machine.transitions)
    assert len(machine.states) == 7


@pytest.mark.parametrize("edge", sorted(EDGES), ids="-".join)
def test_declared_edge(edge: tuple[str, str]) -> None:
    machine = load_delivery_machine()
    target = {(t.from_state, t.trigger): t.to_state for t in machine.transitions}
    result = fold(EDGES[edge])
    last = result.path[-1]
    assert (last.before, last.trigger, last.after) == (*edge, target[edge])
    assert result.state == target[edge]
    assert result.terminal is (target[edge] in ("verified", "stopped"))


def test_no_repair_limit_of_its_own() -> None:
    rows: list[dict[str, Any]] = []
    for new in (B, C, "d" * 40, "e" * 40):
        rows += [RED, {"kind": "head_replaced", "new_head": new, "actor": "writer"}]
    result = fold(rows)
    assert result.state == "awaiting_checks"
    assert result.repairs == 4
    assert fold([*rows, RED]).state == "repair_needed"


def test_a_rerun_is_not_a_repair() -> None:
    result = fold([RED, PENDING, NEW_B])
    assert result.repairs == 0
    assert result.failed_check is None
    assert fold([RED, GREEN]).failed_check is None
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
        "head_replaced",
        "check_green",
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
        ([{**RED, "event_id": "x"}, {**GREEN, "event_id": "x"}], "conflicting"),
        ([{**RED, "parent": "missing"}], "gap or out-of-order"),
        ([RED, {**PENDING, "parent": "missing"}], "gap or out-of-order"),
        (
            [RED, {**PENDING, "observed_at": "2026-01-01T00:00:00Z"}],
            "gap or out-of-order",
        ),
        ([{**RED, "head_sha": B}], "another revision"),
        ([MERGED], "unexpected event"),
        ([GREEN, {**MERGED}, GREEN], "unexpected event"),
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
        (
            [
                *SHORT,
                {
                    **HANDOFF,
                    "command": ["echo", "a", "b"],
                    "declared_command": ["echo", "a", "b"],
                },
            ],
            "required command",
        ),
        (
            [
                *SHORT,
                {
                    **HANDOFF,
                    "command": ["uv", "run"],
                    "declared_command": ["uv", "run"],
                },
            ],
            "required command",
        ),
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
    ],
)
def test_malformed_event_is_refused(row: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        fold([row])


def test_long_history_replays() -> None:
    rows = [PENDING] * 59
    assert len(fold(rows).path) == 59
    assert fold(rows) == fold(rows)


def case(events: int = 3) -> dict[str, Any]:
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
    data = case(5)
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
    data = case(5)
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


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["owners"].pop("ci_owner"), "role assignments"),
        (lambda d: d["owners"].update(extra_owner="x"), "role assignments"),
        (lambda d: d["owners"].update(repair_owner="Reader"), "cannot be the repair"),
        (lambda d: d["owners"].update(rollout_owner="reader"), "cannot be the repair"),
        (lambda d: d["owners"].update(independent_reader="x"), "already assigned"),
        (lambda d: d.pop("delivery"), "delivery"),
        (lambda d: d["delivery"]["events"].pop(1), "gap or out-of-order"),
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
