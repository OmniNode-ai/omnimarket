# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass over fake ports: what is written, in which order, and when nothing is (OMN-27100)."""

from __future__ import annotations

from uuid import UUID

import pytest

from omnimarket.nodes.node_landing_ready_limit_effect import HandlerLandingReadyLimit
from omnimarket.nodes.node_landing_ready_limit_effect.container.container_ready_limit import (
    build_container,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyLimitRequest,
    ModelReadyLimitResult,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    ModelPrLandingLedgerHold,
)
from tests.nodes.node_landing_ready_limit_effect.support import (
    FIRST,
    LABEL,
    MOVED,
    NOW,
    REPO,
    Ports,
    change,
    settings,
    waiting,
)

pytestmark = pytest.mark.unit

CORRELATION = UUID("00000000-0000-4000-8000-000000000001")


def run(
    ports: Ports, request: ModelReadyLimitRequest | None = None
) -> ModelReadyLimitResult:
    handler = build_container(ports).get_service(HandlerLandingReadyLimit)
    result: ModelReadyLimitResult = handler.handle(
        request or ModelReadyLimitRequest(correlation_id=CORRELATION)
    )
    return result


OVER = [change(1), change(2), change(3)]


def test_a_draft_is_labelled_before_it_is_made() -> None:
    ports = Ports(OVER)
    result = run(ports)
    head = f"{3:040x}"
    assert result.acted
    assert ports.writes == [("label", 3, head, LABEL), ("draft", 3, head)]


def test_a_change_comes_back_base_first_at_the_new_head() -> None:
    ports = Ports([waiting(4, FIRST)])
    result = run(ports)
    assert ports.writes == [
        ("update_base", 4, f"{4:040x}"),
        ("ready", 4, MOVED),
        ("unlabel", 4, MOVED, LABEL),
    ]
    assert [(w.move, w.done) for w in result.writes] == [("return", True)]


@pytest.mark.parametrize("fails", ["settings", "changes", "holds", "tickets"])
def test_a_failed_read_changes_nothing_and_says_so(fails: str) -> None:
    ports = Ports(OVER, fails=fails)
    result = run(ports)
    assert ports.writes == []
    assert (result.acted, result.plans) == (False, ())
    assert result.unread == f"{fails}: no answer"


@pytest.mark.parametrize("how", ["act false", "shadow", "request settings"])
def test_a_shadow_pass_decides_and_writes_nothing(how: str) -> None:
    ports = Ports(OVER, config=settings(act=how != "act false"))
    result = run(
        ports,
        ModelReadyLimitRequest(
            correlation_id=CORRELATION,
            shadow=how == "shadow",
            settings=settings() if how == "request settings" else None,
        ),
    )
    assert ports.writes == []
    assert not result.acted
    assert [row.number for row in result.plans[0].moved("draft")] == [3]


def test_nothing_comes_back_after_a_draft_that_failed() -> None:
    changes = [change(1), change(2), waiting(9, FIRST)]
    moved = Ports(changes)
    run(moved)
    assert [w[0] for w in moved.writes] == [
        "label",
        "draft",
        "update_base",
        "ready",
        "unlabel",
    ]
    failed = Ports(changes, fails="draft")
    result = run(failed)
    assert [w[0] for w in failed.writes] == ["label", "draft"]
    assert [(w.done, w.detail) for w in result.writes] == [(False, "draft: refused")]


def test_a_base_that_does_not_go_in_leaves_a_labelled_draft() -> None:
    ports = Ports([waiting(4), waiting(5)], fails="update_base")
    result = run(ports)
    assert [w[:2] for w in ports.writes] == [("update_base", 4), ("update_base", 5)]
    assert not any(w.done for w in result.writes)


@pytest.mark.parametrize(
    ("until_hour", "pr", "drafted"),
    [(13, f"{REPO}#3", False), (11, f"{REPO}#3", True), (13, f"{REPO}#4", True)],
)
def test_only_a_hold_in_force_on_the_change_keeps_it(
    until_hour: int, pr: str, drafted: bool
) -> None:
    hold = ModelPrLandingLedgerHold(
        hold_id="hold-1",
        repo=None,
        pr=pr,
        surface=None,
        until_at=NOW.replace(hour=until_hour),
        raw_row="synthetic hold",
    )
    ports = Ports(OVER, holds=(hold,))
    result = run(ports)
    assert (3 in {r.number for r in result.plans[0].moved("draft")}) is drafted


def test_tickets_are_read_one_level_at_a_time_and_never_past_a_named_one() -> None:
    ports = Ports([change(1, FIRST), change(2), change(9, author="collaborator")])
    run(ports)
    assert ports.asked == [["OMN-11", "OMN-13"]]
