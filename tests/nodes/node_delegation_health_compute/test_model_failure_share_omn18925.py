# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC8: the share of one model's attempts that were not answered raises DEGRADED."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_delegation_health_compute.handlers.handler_delegation_health import (
    HandlerDelegationHealth,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    EnumDelegationHealthFindingKind,
    EnumDelegationHealthVerdict,
    ModelDelegationHealthRequest,
    ModelDelegationHealthVerdict,
)

pytestmark = pytest.mark.unit

Kind = EnumDelegationHealthFindingKind
Verdict = EnumDelegationHealthVerdict
BOUND = {"share_percent": 50, "min_attempts": 10}


def _count(**fields: int) -> dict[str, Any]:
    return {"model": "local-model-a", "backend_id": "local-coder", **fields}


def _run(
    counts: list[dict[str, Any]] | None, bound: dict[str, int] | None
) -> ModelDelegationHealthVerdict:
    payload: dict[str, Any] = {
        "correlation_id": "model-failure-share",
        "quiet_minutes": 60,
        "total_rows": 30,
    }
    if counts is not None:
        payload["model_attempts"] = counts
    if bound is not None:
        payload["model_failure_bound"] = bound
    return HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest.model_validate(payload)
    )


def test_model_failure_share_14_of_20_cut_answers_is_degraded() -> None:
    verdict = _run([_count(attempts=20, length_cut=14)], BOUND)

    assert verdict.verdict is Verdict.DEGRADED
    assert [f.kind for f in verdict.findings] == [Kind.UNANSWERED_SHARE]
    reason = verdict.findings[0].reason
    assert "local-model-a" in reason
    assert "local-coder" in reason
    assert "14 of 20" in reason
    assert "length_cut=14" in reason


def test_model_failure_share_adds_the_three_reasons() -> None:
    verdict = _run(
        [_count(attempts=10, length_cut=2, http_error=2, time_limit=1)], BOUND
    )

    assert verdict.verdict is Verdict.DEGRADED
    reason = verdict.findings[0].reason
    assert "length_cut=2" in reason
    assert "http_error=2" in reason
    assert "time_limit=1" in reason


@pytest.mark.parametrize(
    "counts",
    [
        _count(attempts=20, length_cut=9),
        _count(attempts=9, length_cut=9),
    ],
    ids=["below_share", "below_min_attempts"],
)
def test_model_failure_share_under_the_bound_is_ok(counts: dict[str, Any]) -> None:
    assert _run([counts], BOUND).verdict is Verdict.OK


def test_model_failure_share_without_a_stored_bound_reads_unreadable() -> None:
    verdict = _run([_count(attempts=20, length_cut=14)], None)

    assert verdict.findings == ()
    assert any(
        line.startswith("model failure share: UNREADABLE")
        for line in verdict.not_judged
    )
    assert "model failure share: UNREADABLE" in verdict.summary


def test_model_failure_share_without_attempt_counts_says_it_was_not_judged() -> None:
    verdict = _run(None, BOUND)

    assert any(
        line.startswith("model failure share: not judged")
        for line in verdict.not_judged
    )
