# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The blocked-green-head classes, moved into the escalation plan node: absent, cancelled and unrequired contexts."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_pr_landing_escalation_plan_compute import (
    HandlerLandingBlockedHead,
)
from omnimarket.nodes.node_pr_landing_escalation_plan_compute.models.model_landing_blocked_head import (
    ModelLandingBlockedHeadRequest,
)

pytestmark = pytest.mark.unit

HEAD = "248f3402a6105b6fd4a52275bb814484b7fe5dcb"
DONE = "2026-10-19T01:55:46Z"
RUNS = [
    ["Architectural Compliance Lint", "completed", "success", "2026-10-19T01:25:35Z"],
    ["Hostile Review Gate", "completed", "success", DONE],
]
REQUIRED = ("Architectural Compliance Lint", "CI Summary", "Wire Compatibility Gate")


def _ci(**extra: object) -> dict[str, object]:
    return {
        "sha": HEAD,
        "verdict": "GREEN",
        "red": [],
        "pending": [],
        "runs": RUNS,
        **extra,
    }


def test_escplan_blocked_head_names_the_absent_required_contexts() -> None:
    out = HandlerLandingBlockedHead().handle(
        ModelLandingBlockedHeadRequest(
            ci=_ci(),
            head=HEAD,
            required=REQUIRED,
            merge_state="BLOCKED",
            now="2026-10-19T02:29:39Z",
        )
    )
    assert out.absent == ("CI Summary", "Wire Compatibility Gate")
    assert out.cancelled == ()
    assert out.unrequired == ()


def test_escplan_blocked_head_waits_for_the_head_to_settle_and_for_the_required_set() -> (
    None
):
    soon = ModelLandingBlockedHeadRequest(
        ci=_ci(),
        head=HEAD,
        required=REQUIRED,
        merge_state="BLOCKED",
        now="2026-10-19T02:00:00Z",
    )
    unread = ModelLandingBlockedHeadRequest(
        ci=_ci(),
        head=HEAD,
        required=None,
        merge_state="BLOCKED",
        now="2026-10-19T02:29:39Z",
    )
    assert HandlerLandingBlockedHead().handle(soon).absent == ()
    assert HandlerLandingBlockedHead().handle(unread).absent == ()


def test_escplan_blocked_head_cancelled_required_job_and_unrequired_name() -> None:
    cancelled = _ci(
        runs=[["validate-plugin", "completed", "cancelled", DONE]],
        cancelled=["validate-plugin"],
        detail=[["validate-plugin", "777", DONE]],
    )
    out = HandlerLandingBlockedHead().handle(
        ModelLandingBlockedHeadRequest(
            ci=cancelled,
            head=HEAD,
            required=("validate-plugin",),
            merge_state="BLOCKED",
            now=DONE,
        )
    )
    assert out.cancelled == ("777",)
    unreq = HandlerLandingBlockedHead().handle(
        ModelLandingBlockedHeadRequest(
            ci=cancelled, head=HEAD, required=("ci",), merge_state="UNSTABLE", now=DONE
        )
    )
    assert unreq.unrequired == ("validate-plugin",)
