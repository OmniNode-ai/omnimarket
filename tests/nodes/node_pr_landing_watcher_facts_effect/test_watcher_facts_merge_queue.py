# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20497 AC5: a repository with a merge queue on the base gets no update_branch.

The merge queue fact is the base branch's rules in the watcher state, not whether the pull request
sits in the queue at the moment. The queue tests every change on the current base, so an update
there buys a push and a full CI run for nothing. Only a conflict needs work, and it goes to a
fix worker. Each case runs the watcher facts mapping and then the landing decision.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.landing_decision import ModelLandingFacts
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    load_head_lab_line_rule,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingDegradedReason,
    EnumLandingRedClass,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    default_overlay,
    map_watcher_state,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 26, 6, 0, 0, tzinfo=UTC)
STAMP = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
REPO = default_overlay().repositories[0]
HEAD = "a" * 40
BASE_SHA = "b" * 40


def _state(
    *,
    rule_types: list[str] | None,
    verdict: str = "GREEN",
    merge_state: str = "BEHIND",
    queued: bool = False,
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "last_tick": STAMP,
        "branches": {f"{REPO}@dev": {"sha": BASE_SHA}},
        "prs": {
            f"{REPO}#1": {
                "facts": {
                    "repo": REPO,
                    "number": 1,
                    "state": "OPEN",
                    "draft": False,
                    "head_sha": HEAD,
                    "base": "dev",
                    "node_id": "PR_1",
                    "created_at": (NOW - timedelta(days=1)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                },
                "ci": {
                    "sha": HEAD,
                    "verdict": verdict,
                    "red": ["unit"] if verdict == "RED" else [],
                },
                "review": {"merge_state": merge_state},
                "queued": queued,
            }
        },
    }
    if rule_types is not None:
        state["settings"] = {
            REPO: {"branches": {"dev": {"rules_read": True, "rule_types": rule_types}}}
        }
    return state


def _actions(state: dict[str, Any]) -> list[EnumLandingActionKind]:
    facts = map_watcher_state(
        state, default_overlay(), lab_rule=load_head_lab_line_rule()
    )
    return [a.kind for a in decide_landing(facts).actions]


@pytest.mark.parametrize("verdict", ["GREEN", "RED", "PENDING"])
def test_unqueued_behind_pr_on_a_merge_queue_base_is_never_updated(
    verdict: str,
) -> None:
    state = _state(rule_types=["merge_queue"], verdict=verdict)

    assert (
        map_watcher_state(state, default_overlay(), lab_rule=load_head_lab_line_rule())
        .prs[0]
        .merge_queue
        is True
    )
    assert EnumLandingActionKind.UPDATE_BRANCH not in _actions(state)


def test_green_unqueued_behind_pr_on_a_merge_queue_base_is_merged_as_it_is() -> None:
    assert _actions(_state(rule_types=["merge_queue"])) == [EnumLandingActionKind.MERGE]


def test_a_conflict_on_a_merge_queue_base_goes_to_a_fix_worker() -> None:
    state = _state(rule_types=["merge_queue"], merge_state="DIRTY")

    assert _actions(state) == [EnumLandingActionKind.DISPATCH_WORKER]


@pytest.mark.parametrize(
    "rule_types",
    [[], ["required_status_checks"], None],
    ids=["none", "other", "unread"],
)
def test_a_base_without_a_merge_queue_rule_still_updates_a_behind_head(
    rule_types: list[str] | None,
) -> None:
    state = _state(rule_types=rule_types)

    assert (
        map_watcher_state(state, default_overlay(), lab_rule=load_head_lab_line_rule())
        .prs[0]
        .merge_queue
        is False
    )
    assert _actions(state) == [EnumLandingActionKind.UPDATE_BRANCH]


def test_a_queued_pr_is_a_queue_base_when_the_rules_are_unread() -> None:
    state = _state(rule_types=None, queued=True)

    assert (
        map_watcher_state(state, default_overlay(), lab_rule=load_head_lab_line_rule())
        .prs[0]
        .merge_queue
        is True
    )


def test_a_stale_cancelled_copy_on_a_merge_queue_base_is_named_not_updated() -> None:
    state = _state(rule_types=["merge_queue"], merge_state="BLOCKED")
    state["prs"][f"{REPO}#1"]["ci"]["cancelled"] = ["unit"]
    facts = map_watcher_state(
        state, default_overlay(), lab_rule=load_head_lab_line_rule()
    )

    decision = decide_landing(facts)

    assert decision.actions == ()
    assert [(d.reason, d.subject) for d in decision.degraded] == [
        (EnumLandingDegradedReason.STALE_REFRESH_EXHAUSTED, facts.prs[0].pr)
    ]


@pytest.mark.parametrize(
    ("merge_queue", "expected"),
    [
        (False, [EnumLandingActionKind.UPDATE_BRANCH]),
        (True, [EnumLandingActionKind.DISPATCH_WORKER]),
    ],
    ids=["no-queue", "queue"],
)
def test_a_head_red_only_for_want_of_a_base_fix(
    merge_queue: bool, expected: list[EnumLandingActionKind]
) -> None:
    """The queue cannot take a red head; on its base it goes to a fix worker, not an update."""
    mapped = map_watcher_state(
        _state(rule_types=[], verdict="RED", merge_state="BLOCKED"),
        default_overlay(),
        lab_rule=load_head_lab_line_rule(),
    )
    pr = mapped.prs[0].model_copy(
        update={
            "lacks_base_head": True,
            "merge_queue": merge_queue,
            "red_class": EnumLandingRedClass.PRODUCT,
        }
    )
    repo = pr.pr.partition("#")[0]
    facts = ModelLandingFacts.model_validate(
        {
            **mapped.model_dump(),
            "prs": [pr.model_dump()],
            "base_heads": [{"repo": repo, "head_sha": BASE_SHA}],
            "base_green_checks": [{"repo": repo, "checks": ["unit"]}],
        }
    )

    assert [a.kind for a in decide_landing(facts).actions] == expected
