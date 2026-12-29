# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The four decisions of the lander's one-target window (OMN-28609).

The expected answers come from the written rules of the ticket's criteria.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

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
from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_target import (
    ModelPrLandingWindowTarget,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    admission_holds,
    grant_matches,
    window_allows,
    window_step,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelGithubPrStateFact,
)

NOW = datetime(2026, 12, 28, 3, 0, tzinfo=UTC)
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


def target(**over: object) -> ModelPrLandingWindowTarget:
    facts: dict[str, object] = {
        "repository": "OmniNode-ai/omnimarket",
        "pr_number": 7,
        "pr_node_id": "PR_7",
        "head_sha": HEAD,
        "base_ref": "dev",
        "base_sha": BASE,
        "ticket": "OMN-1",
        "dispatch_id": "d-1",
        "method": "SQUASH",
    }
    facts.update(over)
    return ModelPrLandingWindowTarget.model_validate(facts)


def grant(**over: object) -> ModelPrLandingWindowGrant:
    at_issue = admission()
    facts: dict[str, object] = {
        **target().model_dump(),
        "grant_id": "g-1",
        "window_number": 1,
        "issued_at": NOW - timedelta(minutes=5),
        "expires_at": NOW + timedelta(minutes=5),
        "issuer": "person",
        "admission": at_issue,
        "admission_digest": ModelPrLandingWindowGrant.digest_of(at_issue),
    }
    facts.update(over)
    return ModelPrLandingWindowGrant.model_validate(facts)


# --- (a) grant_matches ---------------------------------------------------------


@pytest.mark.unit
def test_dispatch_requires_one_exact_current_grant_matches() -> None:
    one = grant()
    assert grant_matches([one], target(), NOW) == (one, None)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("grants", "reason"),
    [
        ([], Refusal.NO_GRANT),
        ([grant(), grant(grant_id="g-2")], Refusal.SECOND_GRANT),
        ([grant(), grant(grant_id="g-2", pr_number=8)], Refusal.SECOND_GRANT),
        ([grant(), None], Refusal.SECOND_GRANT),
        ([None], Refusal.MALFORMED_GRANT),
        ([grant(issued_at=NOW + timedelta(seconds=1))], Refusal.FUTURE_GRANT),
        ([grant(expires_at=NOW)], Refusal.EXPIRED_GRANT),
        ([grant(expires_at=NOW - timedelta(seconds=1))], Refusal.EXPIRED_GRANT),
        ([grant(repository="OmniNode-ai/other")], Refusal.MISMATCH_REPOSITORY),
        ([grant(pr_number=8)], Refusal.MISMATCH_PR_NUMBER),
        ([grant(pr_node_id="PR_8")], Refusal.MISMATCH_PR_NODE_ID),
        ([grant(head_sha="c" * 40)], Refusal.MISMATCH_HEAD_SHA),
        ([grant(base_ref="main")], Refusal.MISMATCH_BASE_REF),
        ([grant(base_sha="c" * 40)], Refusal.MISMATCH_BASE_SHA),
        ([grant(ticket="OMN-2")], Refusal.MISMATCH_TICKET),
        ([grant(dispatch_id="d-2")], Refusal.MISMATCH_DISPATCH_ID),
    ],
)
def test_dispatch_requires_one_exact_current_grant_refuses(
    grants: list[ModelPrLandingWindowGrant | None], reason: Refusal
) -> None:
    assert grant_matches(grants, target(), NOW) == (None, reason)


@pytest.mark.unit
def test_dispatch_requires_one_exact_current_grant_method_and_issue_instant() -> None:
    assert grant_matches([grant()], target(method="MERGE"), NOW) == (
        None,
        Refusal.MISMATCH_METHOD,
    )
    now_issued = grant(issued_at=NOW)
    assert grant_matches([now_issued], target(), NOW) == (now_issued, None)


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


# --- (c) admission_holds -------------------------------------------------------


@pytest.mark.unit
def test_target_or_admission_changes_before_send_unchanged_holds() -> None:
    assert admission_holds(admission(), admission()) is None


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
    assert admission_holds(admission(), admission(**{name: None})) == (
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
        ({"base_sha": "c" * 40}, (Refusal.ADMISSION_CHANGED, "base_sha")),
        ({"base_ref": "main"}, (Refusal.ADMISSION_CHANGED, "base_ref")),
        ({"dispatch_pending": False}, (Refusal.ADMISSION_CHANGED, "dispatch_pending")),
        ({"goal_verdict": "held"}, (Refusal.ADMISSION_CHANGED, "goal_verdict")),
        ({"holds": ("hold_row:1",)}, (Refusal.ADMISSION_CHANGED, "holds")),
        ({"mode": "dry_run"}, (Refusal.ADMISSION_CHANGED, "mode")),
        (
            {"base_sha": "c" * 40, "mode": "dry_run"},
            (Refusal.ADMISSION_CHANGED, "base_sha"),
        ),
    ],
)
def test_target_or_admission_changes_before_send_differs(
    over: dict[str, object], answer: tuple[Refusal, str]
) -> None:
    assert admission_holds(admission(), admission(**over)) == answer


@pytest.mark.unit
def test_target_or_admission_changes_before_send_not_pending_at_issue() -> None:
    """A dispatch that is not pending is refused even when issue said the same."""
    before = admission(dispatch_pending=False)
    assert admission_holds(before, before) == (
        Refusal.ADMISSION_CHANGED,
        "dispatch_pending",
    )


# --- (d) window_step -----------------------------------------------------------

_STEPS = {
    (State.CLOSED, Event.OPEN): State.OPEN,
    (State.OPEN, Event.CONSUME): State.CONSUMED,
    (State.CONSUMED, Event.MARK): State.MAY_BE_SENT,
    (State.CONSUMED, Event.REFUSE): State.UNSENT,
    (State.MAY_BE_SENT, Event.WITHHOLD): State.UNSENT,
    (State.CONSUMED, Event.RECOVER): State.UNSENT,
    (State.MAY_BE_SENT, Event.ANSWER_MERGED): State.RECONCILED,
    (State.MAY_BE_SENT, Event.ANSWER_UNKNOWN): State.UNCERTAIN,
    (State.MAY_BE_SENT, Event.RECOVER): State.UNCERTAIN,
    (State.CONSUMED, Event.CLOSE): State.CLOSED,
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
