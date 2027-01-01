# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every landing row freezes its base with its head, from one watcher state read (OMN-28008)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.landing_decision import ModelLandingFacts, ModelLandingPrFacts
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    load_head_lab_line_rule,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    HandlerPrLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    default_overlay,
    map_watcher_state,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 10, 9, 0, 0, tzinfo=UTC)
STAMP = (NOW - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
HEAD = "1" * 40
BASE_TIP = "b" * 40


def _row(branches: dict[str, object]) -> tuple[ModelLandingFacts, ModelLandingPrFacts]:
    state = {
        "last_tick": STAMP,
        "branches": branches,
        "prs": {
            "omnimemory#1": {
                "facts": {
                    "repo": "omnimemory",
                    "number": 1,
                    "state": "OPEN",
                    "draft": False,
                    "head_sha": HEAD,
                    "base": "dev",
                    "node_id": "PR_1",
                    "created_at": "2026-11-09T22:25:22Z",
                },
                "ci": {"sha": HEAD, "verdict": "GREEN"},
                "review": {"merge_state": "CLEAN"},
            }
        },
    }
    facts = map_watcher_state(
        state, default_overlay(), lab_rule=load_head_lab_line_rule()
    )
    (pr,) = facts.prs
    return facts, pr


def _merges(facts: ModelLandingFacts) -> list[str]:
    result = HandlerPrLandingDecision().handle(facts)
    return [a.subject for a in result.actions if a.kind is EnumLandingActionKind.MERGE]


def test_frozen_base_is_captured_in_the_same_read_as_the_head() -> None:
    facts, pr = _row({"omnimemory@dev": {"sha": BASE_TIP}})
    assert (pr.head_sha, pr.base_ref, pr.base_sha) == (HEAD, "dev", BASE_TIP)
    assert pr.suspensions == ()
    assert _merges(facts), "a row with a read base is admitted"


@pytest.mark.parametrize(
    "branches",
    [{}, {"omnimemory@dev": {"sha": ""}}, {"omnimemory@dev": {"unread": {}}}],
)
def test_frozen_base_unread_row_is_marked_and_never_admitted(
    branches: dict[str, object],
) -> None:
    facts, pr = _row(branches)
    assert pr.base_ref == "dev"
    assert pr.base_sha is None
    assert [s.value for s in pr.suspensions] == ["base_unread"]
    assert _merges(facts) == []
