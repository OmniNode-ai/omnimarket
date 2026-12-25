# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27767: the owner verdict over the recorded 2026-12-16T23:45:08Z controller tick (sample)."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_landing_pr_owner_verdict_compute.handlers.handler_landing_pr_owner_verdict import (
    HandlerLandingPrOwnerVerdict,
)
from omnimarket.nodes.node_landing_pr_owner_verdict_compute.models.model_landing_pr_owner_verdict import (
    ModelLandingPrOwnerVerdictRequest,
    ModelLandingPrOwnerVerdictResult,
)

TICK_AT = "2026-12-16T23:45:08Z"
# The recorded sample: 14 red PRs the active-work rows called ownerless.
REASONS = {
    "repo#1": "worker_running",
    "repo#2": "worker_running",
    "repo#3": "pending_ci",
    "repo#4": "pending_ci",
    "repo#5": "pending_ci",
    "repo#6": "queued",
    "repo#7": "head_cap",
    "repo#8": "no_result_file",
    "repo#9": "escalation_exhausted",
    "repo#10": "goal_paused",
    "repo#11": "goal_paused",
    "repo#12": "external:OMN-27000",
    "repo#13": "ready",
    "repo#14": "head_cap",
}


def _request(**over: object) -> ModelLandingPrOwnerVerdictRequest:
    base: dict[str, object] = {
        "now": "2026-12-16T23:46:00Z",
        "tick_at": TICK_AT,
        "pr_reasons": REASONS,
        "worker_gated": {"repo#7": "head_cap"},
        "deferred": ["repo#14"],
        "leases": {"repo#1": "lease-a", "repo#2": "lease-b"},
        "prs": sorted(REASONS),
    }
    base.update(over)
    return ModelLandingPrOwnerVerdictRequest.model_validate(base)


def _cells(result: ModelLandingPrOwnerVerdictResult) -> dict[str, tuple[str, str]]:
    return {r.pr: (r.owner, r.action) for r in result.rows}


def test_controller_words_read_controller_never_no_live_owner() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    for pr in ("repo#1", "repo#2", "repo#3", "repo#4", "repo#5", "repo#6", "repo#13"):
        assert cells[pr][0] == "controller", pr
        assert cells[pr][0] != "no live owner"


def test_needs_a_push_words() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    for pr in ("repo#7", "repo#8", "repo#9"):
        assert cells[pr] == ("no live owner", "needs a push"), pr


def test_external_reads_wait_for_ref() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    assert cells["repo#12"][1] == "wait for OMN-27000"


def test_goal_paused_reads_goal_list() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    assert cells["repo#10"] == ("goal list", "goal list")
    assert cells["repo#11"] == ("goal list", "goal list")


def test_deferred_reads_deferred_by_class_budget() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    assert cells["repo#14"] == ("controller", "deferred by class budget")


def test_every_pr_gets_one_row_and_a_pr_missing_from_the_tick_is_named() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(
        _request(prs=[*sorted(REASONS), "repo#99"])
    )
    cells = _cells(result)
    assert len(result.rows) == 15
    assert cells["repo#99"] == ("no live owner", "unread: the tick holds no reason")


def test_worker_running_with_no_lease_is_noted_but_still_controller() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(_request(leases={}))
    row = next(r for r in result.rows if r.pr == "repo#1")
    assert row.owner == "controller"
    assert "no lease" in row.detail


def test_stale_tick_is_refused_and_names_its_age() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(_request(now="2026-12-16T23:55:09Z"))
    assert result.status == "stale"
    assert result.rows == []
    assert result.age_seconds == 601
    assert "601" in result.refusal


def test_stale_tick_boundary_ten_minutes_is_read() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(_request(now="2026-12-16T23:55:08Z"))
    assert result.status == "read"


@pytest.mark.parametrize("now", ["2026-12-16T23:40:00Z"])
def test_a_tick_from_the_future_is_refused(now: str) -> None:
    assert HandlerLandingPrOwnerVerdict().handle(_request(now=now)).status == "stale"


# Words as the controller writes them (suffixes and gates ride in the word itself).
def test_suffixed_controller_words_read_controller() -> None:
    reasons = {
        "repo#1": "worker_running:queue_rejected",
        "repo#2": "armed",
        "repo#3": "await_arm",
    }
    cells = _cells(
        HandlerLandingPrOwnerVerdict().handle(
            _request(pr_reasons=reasons, prs=sorted(reasons), deferred=[])
        )
    )
    assert {c[0] for c in cells.values()} == {"controller"}


def test_gate_named_in_word_or_worker_gated_reads_needs_a_push() -> None:
    reasons = {
        "repo#1": "gated:worker_gate:head_cap",
        "repo#2": "gated:pending_required",
    }
    cells = _cells(
        HandlerLandingPrOwnerVerdict().handle(
            _request(
                pr_reasons=reasons,
                worker_gated={"repo#2": "no_result_file"},
                prs=sorted(reasons),
                deferred=[],
            )
        )
    )
    assert cells["repo#1"][1] == "needs a push"
    assert cells["repo#2"][1] == "needs a push"


def test_stale_tick_copy_older_than_the_controller_host_is_refused() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(
        _request(now="2026-12-16T23:46:00Z", controller_tick_at="2026-12-16T23:50:00Z")
    )
    assert result.status == "stale"
    assert result.rows == []
    assert TICK_AT in result.refusal
    assert "2026-12-16T23:50:00Z" in result.refusal


def test_stale_tick_copy_equal_to_the_controller_host_is_read() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(_request(controller_tick_at=TICK_AT))
    assert result.status == "read"
