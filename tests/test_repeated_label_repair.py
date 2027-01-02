# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Repeated-label repair plans and their removal through the write node."""

from __future__ import annotations

import asyncio
import importlib
from importlib.resources import files
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_label_repair import (
    HandlerLabelRepair,
)
from omnimarket.nodes.node_create_ticket.models.model_label_repair import (
    ModelLabelRepairPlan,
    ModelLabelRepairRequest,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    doubled_labels,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.occ_contract_pin import criterion_hash, item_text
from tests.nodes.node_create_ticket.test_compact_result import _handler, _Tracker

pytestmark = pytest.mark.unit


def plan_label_repair(
    description: str, pinned_hashes: frozenset[str] = frozenset()
) -> ModelLabelRepairPlan:
    return HandlerLabelRepair().handle(
        ModelLabelRepairRequest(description=description, pinned_hashes=pinned_hashes)
    )


def _body(*criteria: str) -> str:
    return f"Gate: OMN-1\n\n## Acceptance criteria\n\n{'\n'.join(criteria)}\n\n## Notes\n\nsecret body text\n"


def _run(
    tracker: _Tracker,
    line: str,
    operation: str = "remove_criterion",
    **fields: Any,
) -> ModelTicketWriteCompleted | ModelTicketWriteFailed:
    node = HandlerLinearTicketWriteEffect(handler_factory=lambda _: _handler(tracker))
    request = ModelTicketWriteRequest.model_validate(
        {
            "operation": operation,
            "ticket_id": "OMN-91002",
            "criterion_line": line,
            "requesting_principal": "worker",
            "correlation_id": uuid4(),
            "idempotency_key": str(uuid4()),
            "requested_by_lane": "lane-test",
            **fields,
        }
    )
    terminal = asyncio.run(node.handle(request))
    assert isinstance(terminal, ModelTicketWriteCompleted | ModelTicketWriteFailed)
    return terminal


def _apply(description: str, plan: ModelLabelRepairPlan) -> str:
    tracker = _Tracker(description=description)
    for line in plan.remove:
        terminal = _run(tracker, line)
        assert isinstance(terminal, ModelTicketWriteCompleted), terminal
    return tracker.description


def test_repair_pass_removes_older_same_sentence_and_leaves_differing() -> None:
    old = "- [ ] AC1: the gate passes -- falsifier: gate fails"
    new = "- [ ] AC1: the gate passes -- falsifier: gate times out"
    ac2a = "- [ ] AC2: first wording -- falsifier: x"
    ac2b = "- [ ] AC2: second wording -- falsifier: y"
    desc = _body(old, new, ac2a, ac2b)
    plan = plan_label_repair(desc)
    assert plan.remove == (old,)
    assert plan.differing == ("AC2",)
    assert plan.held == ()
    assert plan.falsifier_differs == ("AC1",)
    result = _apply(desc, plan)
    assert result.count("AC1:") == 1
    assert new in result
    assert old not in result
    assert ac2a in result
    assert ac2b in result


def test_ticked_line_kept_over_a_newer_one() -> None:
    ticked = "- [x] AC1: the gate passes -- falsifier: x"
    newer = "- [ ] AC1: the gate passes -- falsifier: y"
    plan = plan_label_repair(_body(ticked, newer))
    assert plan.remove == (newer,)
    assert plan.held == ()


def test_pinned_line_kept_and_two_pinned_hashes_held() -> None:
    old = "- [ ] AC1: the gate passes -- falsifier: x"
    new = "- [ ] AC1: the gate passes -- falsifier: y"
    pinned = frozenset({criterion_hash(item_text(old))})
    plan = plan_label_repair(_body(old, new), pinned_hashes=pinned)
    assert plan.remove == (new,)
    both = frozenset({criterion_hash(item_text(old)), criterion_hash(item_text(new))})
    plan2 = plan_label_repair(_body(old, new), pinned_hashes=both)
    assert plan2.remove == ()
    assert plan2.held == ("AC1",)


def test_continuation_line_held() -> None:
    old = "- [ ] AC1: the gate passes -- falsifier: x"
    new = "- [ ] AC1: the gate passes -- falsifier: y"
    desc = (
        f"Gate: OMN-1\n\n## Acceptance criteria\n\n{old}\n{new}\n  evidence: see run\n"
    )
    plan = plan_label_repair(desc)
    assert plan.remove == ()
    assert plan.held == ("AC1",)


def test_formatting_only_repaired_case_difference_differing() -> None:
    old = "- [ ] AC1: **the gate** passes -- falsifier: x"
    new = "- [ ] AC1: the gate passes -- falsifier: x"
    plan = plan_label_repair(_body(old, new))
    assert plan.remove == (old,)
    assert plan.differing == ()
    upper = "- [ ] AC1: the Gate passes -- falsifier: x"
    plan2 = plan_label_repair(_body(new, upper))
    assert plan2.remove == ()
    assert plan2.differing == ("AC1",)


def test_identical_twins_leave_one() -> None:
    line = "- [ ] AC1: the gate passes -- falsifier: x"
    plan = plan_label_repair(_body(line, line))
    assert plan.remove == (line,)
    assert plan.falsifier_differs == ()
    assert _apply(_body(line, line), plan).count("AC1:") == 1


def test_single_line_per_label_plans_nothing() -> None:
    plan = plan_label_repair(
        _body("- [ ] AC1: one -- falsifier: x", "- [ ] AC2: two -- falsifier: y")
    )
    assert plan == plan.__class__(
        remove=(), differing=(), held=(), falsifier_differs=()
    )


def test_a_pinned_line_never_costs_a_tick() -> None:
    pinned_line = "- [ ] AC1: the gate passes -- falsifier: x"
    ticked = "- [x] AC1: the gate passes -- falsifier: y"
    pins = frozenset({criterion_hash(item_text(pinned_line))})
    plan = plan_label_repair(_body(ticked, pinned_line), pinned_hashes=pins)
    assert plan.remove == ()
    assert plan.held == ("AC1",)


def test_wrapped_line_at_the_margin_is_held_and_a_heading_is_not_a_wrap() -> None:
    old = "- [ ] AC1: the gate passes -- falsifier: x"
    new = "- [ ] AC1: the gate passes -- falsifier: y"
    wrapped = f"## Acceptance criteria\n\n{old}\n{new}\nonly on the second run\n"
    assert plan_label_repair(wrapped).held == ("AC1",)
    headed = f"## Acceptance criteria\n\n{old}\n{new}\n## Notes\n"
    assert plan_label_repair(headed).remove == (old,)


def test_the_line_with_a_falsifier_is_kept_over_a_newer_one_without() -> None:
    with_clause = "- [ ] AC1: the gate passes -- falsifier: x"
    bare = "- [ ] AC1: the gate passes"
    plan = plan_label_repair(_body(with_clause, bare))
    assert plan.remove == (bare,)


def test_a_single_asterisk_is_part_of_the_sentence() -> None:
    glob = "- [ ] AC1: every *.py file is read -- falsifier: x"
    plain = "- [ ] AC1: every .py file is read -- falsifier: x"
    plan = plan_label_repair(_body(glob, plain))
    assert plan.remove == ()
    assert plan.differing == ("AC1",)


def test_a_copy_that_cannot_be_removed_holds_the_whole_label() -> None:
    old = "- [ ] AC1: the gate passes -- falsifier: x"
    new = "- [ ] AC1: the gate passes -- falsifier: y"
    bold = "- [ ] **AC1**: the gate passes -- falsifier: z"
    plan = plan_label_repair(_body(old, new, bold))
    assert plan.remove == ()
    assert plan.held == ("AC1",)
    assert plan.differing == ()


def test_two_copies_with_no_checkbox_line_are_held() -> None:
    copy = "AC1: the gate passes -- falsifier: x"
    other = "AC1: the gate passes -- falsifier: y"
    plan = plan_label_repair(f"## Acceptance criteria\n\n{copy}\n\n{other}\n")
    assert plan.remove == ()
    assert plan.held == ("AC1",)


def test_a_capital_on_the_first_word_is_the_same_sentence() -> None:
    old = "- [ ] AC1: The gate passes -- falsifier: x"
    new = "- [ ] AC1: the gate passes -- falsifier: x"
    assert plan_label_repair(_body(old, new)).remove == (old,)


_OLD = "- [ ] AC1: the gate passes -- falsifier: x"
_PLAIN = "AC1: the gate passes -- falsifier: y"


def _restated(old: str = _OLD, plain: str = _PLAIN, after: str = "") -> str:
    return (
        f"## Acceptance criteria\n\n{old}\n\n## Acceptance criteria\n\n{plain}\n{after}"
    )


def test_a_plain_restatement_is_carried_onto_the_checkbox_through_the_node() -> None:
    desc = _restated(after="AC2: other -- falsifier: z\n")
    plan = plan_label_repair(desc)
    new = f"- [ ] {_PLAIN}"
    assert plan.replace == ((_OLD, new),)
    assert plan.remove == ()
    assert plan.held == ()
    assert plan.falsifier_differs == ("AC1",)
    tracker = _Tracker(description=desc)
    terminal = _run(tracker, _OLD, operation="replace_criterion", replacement_line=new)
    assert isinstance(terminal, ModelTicketWriteCompleted), terminal
    assert new in tracker.description
    assert _OLD not in tracker.description
    assert not doubled_labels(tracker.description)


@pytest.mark.parametrize(
    "desc",
    [
        _restated(old=_OLD.replace("[ ]", "[x]")),
        _restated(after="and only on the second run\n"),
        _restated(plain="AC1: the gate passes"),
        _restated(after="\nAC1: the gate passes -- falsifier: q\n"),
        _restated(old=f"{_OLD}\n  evidence: see run"),
    ],
    ids=["ticked", "wrapped", "falsifier-lost", "two-restatements", "evidence"],
)
def test_a_restatement_that_would_lose_something_is_held(desc: str) -> None:
    plan = plan_label_repair(desc)
    assert plan.replace == ()
    assert plan.held == ("AC1",)


def test_a_bound_checkbox_line_is_never_rewritten() -> None:
    pins = frozenset({criterion_hash(item_text(_OLD))})
    plan = plan_label_repair(_restated(), pinned_hashes=pins)
    assert plan.replace == ()
    assert plan.held == ("AC1",)


def test_a_bulleted_copy_is_not_a_plain_restatement() -> None:
    plan = plan_label_repair(_restated(plain=f"* {_PLAIN}"))
    assert plan.replace == ()
    assert plan.held == ("AC1",)


def test_the_ticket_node_contract_names_the_planner_handler() -> None:
    contract = yaml.safe_load(
        (files("omnimarket.nodes.node_create_ticket") / "contract.yaml").read_text()
    )
    bound = {
        entry["operation"]: entry["handler"]
        for entry in contract["handler_routing"]["handlers"]
    }["plan_label_repair"]
    named = getattr(importlib.import_module(bound["module"]), bound["name"])
    assert named is HandlerLabelRepair


def test_a_closing_full_stop_is_the_same_sentence() -> None:
    old = "- [ ] AC1: the gate passes."
    new = "- [ ] AC1: the gate passes"
    assert plan_label_repair(_body(old, new)).remove == (old,)


def test_an_indented_list_item_under_a_copy_holds_the_label() -> None:
    old = "- [ ] AC1: the gate passes -- falsifier: x"
    new = "- [ ] AC1: the gate passes -- falsifier: y"
    plan = plan_label_repair(_body(old, new, "  - seen on the second run"))
    assert plan.remove == ()
    assert plan.held == ("AC1",)


def test_the_request_needs_only_a_description_and_refuses_other_fields() -> None:
    assert ModelLabelRepairRequest(description="x").pinned_hashes == frozenset()
    with pytest.raises(ValidationError):
        ModelLabelRepairRequest.model_validate({"description": "x", "pinned": []})
