# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sprint closer sends Done only when the closeout decision node answered that the ticket may close (OMN-28273).

Every case drives ``run_ticket`` over the production wiring. The closer's own eligibility rule passes in all of
them, so a Done that is not written is the decision node's answer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)
from omnimarket.nodes.node_sprint_closer_effect.models import ModelSprintCloserPlan
from tests.nodes.node_sprint_closer_effect import closer_seam
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    DESCRIPTION,
    MERGED_REF,
    TICKET,
    Linear,
    World,
    assert_done,
    assert_held,
    watcher_pr,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def test_asks_decision_node_and_sets_done_when_it_allows(world: World) -> None:
    linear = Linear(DESCRIPTION + f"\nLanded in {MERGED_REF}\n")
    assert_done(world.run(linear), linear)


def test_asks_decision_node_refusal_exclusion_list(world: World) -> None:
    world.exclude(TICKET)
    linear = Linear()
    assert_held(world.run(linear), linear, "exclusion:listed")


@pytest.mark.parametrize(
    ("cited", "open_pr", "named"),
    [
        (
            " ".join(f"OmniNode-ai/omnimarket#{n}" for n in range(100, 126)),
            None,
            "cited-prs:over-limit",
        ),
        ("The follow-up is PR #9.", None, "cited-prs:unresolvable"),
        ("Needs OmniNode-ai/omnimarket#13.", (13, "OPEN"), "cited-prs:open"),
        (
            "Needs OmniNode-ai/omnimarket#14.",
            (14, "CLOSED"),
            "cited-prs:closed-unmerged",
        ),
        (
            "OmniNode-ai/omnimarket#14 superseded by OmniNode-ai/omnimarket#13",
            (13, "OPEN"),
            "cited-prs:open",
        ),
    ],
    ids=["over-limit", "unresolvable", "open", "closed-unmerged", "successor-open"],
)
def test_asks_decision_node_refusal_cited_pull_requests(
    world: World, cited: str, open_pr: tuple[int, str] | None, named: str
) -> None:
    prs = [watcher_pr(7, "MERGED", f"fix({TICKET}): the work")]
    if open_pr is not None:
        prs.append(watcher_pr(open_pr[0], open_pr[1], "another change"))
    if "superseded" in cited:
        prs.append(watcher_pr(14, "CLOSED", "the replaced change"))
    world.watcher(*prs)
    linear = Linear(DESCRIPTION + f"\n{cited}\n")
    assert_held(world.run(linear), linear, named)


def test_asks_decision_node_refusal_open_children(world: World) -> None:
    linear = Linear(children=(("OMN-2", "started"),))
    assert_held(world.run(linear), linear, "children:open", "OMN-2")


def test_asks_decision_node_refusal_unread_fact(world: World) -> None:
    linear = Linear(broken=("relations",))
    assert_held(world.run(linear), linear, "children:unread")


def test_asks_decision_node_refusal_reopened_on_the_same_verdict(world: World) -> None:
    world.store_verdict()
    linear = Linear(reopened=True)
    assert_held(world.run(linear), linear, "reopened:unchanged")


def test_asks_decision_node_refusal_reopened_with_no_stored_verdict(
    world: World,
) -> None:
    linear = Linear(reopened=True)
    assert_held(world.run(linear), linear, "reopened:verdict-unread")


def test_asks_decision_node_refusal_closer_actor_unread(world: World) -> None:
    world.store_verdict(total_checks=2, verified_count=2)
    linear = Linear(reopened=True, broken=("writer",))
    assert_held(world.run(linear), linear, "history:closer-unread")


def test_asks_decision_node_error_holds(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(self: HandlerDodCloseoutSweep, request: object) -> Any:
        raise LookupError("boom")

    monkeypatch.setattr(HandlerDodCloseoutSweep, "handle", fails)
    linear = Linear()
    assert_held(world.run(linear), linear, "closeout decision", "LookupError")


def test_asks_decision_node_no_answer_holds(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def silent(*_args: object) -> None:
        return None

    monkeypatch.setattr(HandlerDodCloseoutSweep, "handle", silent)
    linear = Linear()
    assert_held(world.run(linear), linear, "closeout decision", "no answer")


def test_asks_decision_node_fills_the_facts_again_on_each_read(world: World) -> None:
    """One closer reads the ticket three times: each answer names that read's failed fact and no earlier one."""
    world.exclude(TICKET)
    linear = Linear(children=(("OMN-2", "started"),))
    closer = world.sources(linear)
    plan = ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=(closer_seam.OWNER,),
        actor="test (none)",
        dry_run=False,
    )

    assert_held(closer.run_ticket(plan, TICKET), linear, "exclusion:listed")

    world.exclude()
    second = closer.run_ticket(plan, TICKET)
    assert_held(second, linear, "children:open", "OMN-2")
    assert "exclusion:listed" not in "\n".join(second.missing)

    linear.children = ()
    assert_done(closer.run_ticket(plan, TICKET), linear)
