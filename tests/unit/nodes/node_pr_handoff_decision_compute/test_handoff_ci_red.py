# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""pr-handoff's decision refuses a needs=land handoff whose head the watcher reads RED (OMN-28126).

The case is omnimarket#8411 on 2026-12-21: head 45dc7faa40c9 had four required checks failed between
17:21Z and 17:22Z, and the lane handed it to the landing controller at 17:27:02Z. The decision node read the
watcher observation and never read its ``ci_verdict``, so the hand-off was accepted, the lane ended with
TERMINAL handed-off, and the red had no owner. The refusal names the red checks so the lane that owns the red
keeps it. Every refusal has its control: the same request with a green, pending or no verdict is ready.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.pr_handoff import (
    EnumPrHandoffErrorCode,
    EnumPrHandoffNeeds,
    EnumPrHandoffVerdict,
    ModelPrHandoffDecision,
    ModelPrHandoffDecisionRequest,
)
from omnimarket.nodes.node_pr_handoff_decision_compute.handlers.handler_pr_handoff_decision import (
    HandlerPrHandoffDecision,
)
from tests.chains.pr_handoff import _builders as b

pytestmark = pytest.mark.unit

CID = UUID("6f0c3a52-8d2b-4a51-9a50-55a1d3f2b0c6")
E = EnumPrHandoffErrorCode

# The four checks omnimarket#8411 read red at head 45dc7faa40c9 when it was handed off (the PR watcher's red facts).
RECORDED_RED_8411 = [
    "CI Summary",
    "Coverage Sweep Gate",
    "Repo Evidence Dependency",
    "repo-evidence / dod-verify",
]


def _decide(
    *, needs: EnumPrHandoffNeeds | None = None, **observation: Any
) -> ModelPrHandoffDecision:
    request: dict[str, Any] = {} if needs is None else {"needs": needs}
    return HandlerPrHandoffDecision().handle(
        ModelPrHandoffDecisionRequest(
            request=b.request(CID, **request),
            observation=b.observation(b.at(60), **observation).observation(),
            landing_scope=b.landing_scope(),
            now=b.at(60),
        )
    )


def test_the_recorded_red_head_of_omnimarket_8411_is_refused_with_its_checks_named() -> (
    None
):
    decision = _decide(ci_verdict="RED", red_contexts=RECORDED_RED_8411)
    assert decision.verdict is EnumPrHandoffVerdict.REFUSE
    assert decision.error_code is E.CI_RED
    assert decision.rows is None
    assert decision.live_head_sha == b.HEAD
    for check in RECORDED_RED_8411:
        assert check in decision.detail


@pytest.mark.parametrize("verdict", ["GREEN", "PENDING", "NONE"])
def test_a_head_that_is_not_red_is_ready_as_before(verdict: str) -> None:
    assert (
        _decide(ci_verdict=verdict, red_contexts=[]).verdict
        is EnumPrHandoffVerdict.READY
    )


def test_a_companion_handoff_waits_on_a_red_head_by_design_and_is_ready() -> None:
    decision = _decide(
        needs=EnumPrHandoffNeeds.COMPANION,
        ci_verdict="RED",
        red_contexts=RECORDED_RED_8411,
    )
    assert decision.verdict is EnumPrHandoffVerdict.READY
