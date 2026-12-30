# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decisions of the lander's one-target window (OMN-28609).

The expected answers come from the written rules of the ticket's criteria.
"""

from __future__ import annotations

import pytest

from omnimarket.models.pr_landing_window.enum_pr_landing_window_event import (
    EnumPrLandingWindowEvent as Event,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal as Refusal,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState as State,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_admission import (
    ModelPrLandingWindowAdmission,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    admission_refusal,
    window_allows,
    window_step,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelGithubPrStateFact,
)

HEAD = "a" * 40
BASE = "b" * 40


def admission(**over: object) -> ModelPrLandingWindowAdmission:
    facts: dict[str, object] = {
        "head_sha": HEAD,
        "base_ref": "dev",
        "base_sha": BASE,
        "dispatch_pending": True,
        "goal_verdict": "admitted",
        "holds": (),
        "kill_switch": False,
        "mode": "enforce",
        "proof_head_sha": HEAD,
    }
    facts.update(over)
    return ModelPrLandingWindowAdmission.model_validate(facts)


# --- (b) window_allows ---------------------------------------------------------


def pr_state(**over: object) -> ModelGithubPrStateFact:
    facts: dict[str, object] = {
        "pr_node_id": "PR_7",
        "pr_number": 7,
        "head_sha": HEAD,
        "base_ref": "dev",
        "base_sha": BASE,
        "draft": False,
        "title": "OMN-1 a change",
        "labels": (),
        "state": "open",
        "merged": False,
        "auto_merge_armed": False,
        "in_merge_queue": False,
        "merge_queue_enabled": False,
        "auto_merge_allowed": True,
        "mergeable_state": "clean",
    }
    facts.update(over)
    return ModelGithubPrStateFact.model_validate(facts)


@pytest.mark.unit
def test_window_refuses_every_other_mutation_allows_one_clean_squash() -> None:
    assert window_allows("arm_auto_merge", "SQUASH", HEAD, pr_state(), True) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "operation",
    [
        "enqueue",
        "rerun_runs",
        "update_branch",
        "disarm",
        "close",
        "comment",
        "retarget",
        "rerun_cancelled_job",
        "rerun_summary_job",
        "rerun_check_copy",
    ],
)
def test_window_refuses_every_other_mutation_by_operation(operation: str) -> None:
    assert (
        window_allows(operation, "SQUASH", HEAD, pr_state(), True)
        is Refusal.NOT_AN_IMMEDIATE_SQUASH
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"state": "closed"}, Refusal.NOT_OPEN),
        ({"merged": True}, Refusal.NOT_OPEN),
        ({"draft": True}, Refusal.IS_DRAFT),
        ({"head_sha": "c" * 40}, Refusal.HEAD_MOVED),
        ({"mergeable_state": "unstable"}, Refusal.NOT_CLEAN),
        ({"mergeable_state": "has_hooks"}, Refusal.NOT_CLEAN),
        ({"mergeable_state": None}, Refusal.NOT_CLEAN),
        ({"auto_merge_armed": True}, Refusal.ARMED),
        ({"in_merge_queue": True}, Refusal.QUEUED),
        ({"in_merge_queue": None}, Refusal.QUEUED),
        ({"merge_queue_enabled": True}, Refusal.MERGE_QUEUE_REQUIRED),
        ({"merge_queue_enabled": None}, Refusal.MERGE_QUEUE_REQUIRED),
    ],
)
def test_window_refuses_every_other_mutation_by_change_state(
    over: dict[str, object], reason: Refusal
) -> None:
    assert (
        window_allows("arm_auto_merge", "SQUASH", HEAD, pr_state(**over), True)
        is reason
    )


@pytest.mark.unit
def test_window_refuses_every_other_mutation_method_and_unreadable_arm() -> None:
    assert (
        window_allows("arm_auto_merge", "MERGE", HEAD, pr_state(), True)
        is Refusal.NOT_AN_IMMEDIATE_SQUASH
    )
    assert (
        window_allows("arm_auto_merge", "SQUASH", HEAD, pr_state(), False)
        is Refusal.ARMED_STATE_UNREADABLE
    )


# --- (c) admission_refusal -----------------------------------------------------


@pytest.mark.unit
def test_target_or_admission_changes_before_send_all_admit() -> None:
    assert admission_refusal(admission()) is None
    assert admission_refusal(admission(goal_verdict="not_required")) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "name",
    [
        "head_sha",
        "base_ref",
        "base_sha",
        "dispatch_pending",
        "goal_verdict",
        "holds",
        "kill_switch",
        "mode",
        "proof_head_sha",
    ],
)
def test_target_or_admission_changes_before_send_unread(name: str) -> None:
    assert admission_refusal(admission(**{name: None})) == (
        Refusal.ADMISSION_UNREAD,
        name,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("over", "answer"),
    [
        ({"kill_switch": True}, (Refusal.KILL_SWITCH, "kill_switch")),
        ({"proof_head_sha": "c" * 40}, (Refusal.PROOF_MISSING, "proof_head_sha")),
        ({"proof_head_sha": HEAD[:12]}, (Refusal.PROOF_MISSING, "proof_head_sha")),
        ({"dispatch_pending": False}, (Refusal.ADMISSION_CHANGED, "dispatch_pending")),
        ({"goal_verdict": "held"}, (Refusal.GATE_REFUSED, "goal_verdict")),
        ({"holds": ("hold_row:1",)}, (Refusal.GATE_REFUSED, "holds")),
        ({"mode": "dry_run"}, (Refusal.GATE_REFUSED, "mode")),
    ],
)
def test_target_or_admission_changes_before_send_withheld(
    over: dict[str, object], answer: tuple[Refusal, str]
) -> None:
    assert admission_refusal(admission(**over)) == answer


# --- (d) window_step -----------------------------------------------------------

_STEPS = {
    (State.CLOSED, Event.OPEN): State.OPEN,
    (State.OPEN, Event.CONSUME): State.CONSUMED,
    (State.CONSUMED, Event.MARK): State.MAY_BE_SENT,
    (State.CONSUMED, Event.REFUSE): State.UNSENT,
    (State.MAY_BE_SENT, Event.WITHHOLD): State.UNSENT,
    (State.MAY_BE_SENT, Event.ANSWER_MERGED): State.RECONCILED,
    (State.MAY_BE_SENT, Event.ANSWER_UNKNOWN): State.UNCERTAIN,
    (State.MAY_BE_SENT, Event.RECOVER): State.UNCERTAIN,
    (State.CONSUMED, Event.OBSERVED_MERGE): State.RECONCILED,
    (State.MAY_BE_SENT, Event.OBSERVED_MERGE): State.RECONCILED,
    (State.UNCERTAIN, Event.OBSERVED_MERGE): State.RECONCILED,
    (State.UNSENT, Event.CLOSE): State.CLOSED,
    (State.RECONCILED, Event.CLOSE): State.CLOSED,
}


@pytest.mark.unit
@pytest.mark.parametrize("state", list(State))
@pytest.mark.parametrize("event", list(Event))
def test_grant_survives_race_crash_and_replay_window_step(
    state: State, event: Event
) -> None:
    assert window_step(state, event) == _STEPS.get((state, event))
