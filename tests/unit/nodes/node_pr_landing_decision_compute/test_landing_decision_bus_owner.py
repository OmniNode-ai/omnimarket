# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing decision sends no worker to a PR or cause the bus path owns (OMN-20730, plan slice S5).

The red-CI bus path (node_pr_lifecycle_orchestrator) writes a durable owner claim per member PR once it acts on a
class. The decision node reads those claims as ``bus_owners`` and defers: one owner fleet-wide, so the bus owner and
a controller worker never fix the same red.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingBusOwner,
    ModelLandingFacts,
)

REPO = "OmniNode-ai/omniclaude"
KEY = f"{REPO}#4821"
HEAD = "97470fc26d92917d414ce80c5f679faeed9f721b"
MATCH = "pr_number"
OWNER_KEY = f"cause:{REPO}:0123456789ab"


def _pr(**fields: Any) -> dict[str, Any]:
    return {
        "pr": KEY,
        "head_sha": HEAD,
        "state": "open",
        "ci": "red",
        "red_class": "product",
        "red_checks": ["Tests Gate", "CI Summary"],
        "merge_state": "blocked",
        "lacks_base_head": False,
        "suspensions": [],
        "collaborator": False,
        "created_at": "2026-12-12T10:00:00Z",
        **fields,
    }


def _decide(bus_owners: list[dict[str, Any]]) -> ModelLandingDecision:
    return decide_landing(
        ModelLandingFacts.model_validate(
            {
                "tick": 1,
                "observed_at": "2026-12-12T12:15:00Z",
                "prs": [_pr()],
                "state": {"last_tick": 0},
                "bus_owners": bus_owners,
            }
        )
    )


def _dispatches(decision: ModelLandingDecision) -> list[str]:
    return [
        a.subject
        for a in decision.actions
        if a.kind is EnumLandingActionKind.DISPATCH_WORKER
    ]


def _owner(repo: str = REPO, pr_number: int = 4821) -> dict[str, Any]:
    return {"repo": repo, "pr_number": pr_number, "owner_key": OWNER_KEY}


@pytest.mark.unit
def test_control_without_a_bus_owner_the_red_pr_gets_its_worker() -> None:
    assert _dispatches(_decide([])) == [KEY]


@pytest.mark.unit
def test_a_pr_the_bus_path_owns_gets_no_worker() -> None:
    assert _dispatches(_decide([_owner()])) == []


@pytest.mark.unit
def test_an_owner_on_another_pr_of_the_repo_does_not_hold_it() -> None:
    assert _dispatches(_decide([_owner(pr_number=4822)])) == [KEY]


@pytest.mark.unit
def test_an_owner_on_the_same_number_in_another_repo_does_not_hold_it() -> None:
    assert _dispatches(_decide([_owner(repo="OmniNode-ai/omnimarket")])) == [KEY]


@pytest.mark.unit
def test_bus_owner_model_refuses_a_non_positive_pr_number() -> None:
    with pytest.raises(ValueError, match=MATCH):
        ModelLandingBusOwner.model_validate(_owner(pr_number=0))
