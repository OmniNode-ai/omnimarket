# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merge of a landing tick: the gate's holds, then the merge at head (OMN-27676).

Each case carries the tick numbers and the ``merge`` outcome the controller recorded:
deferred 16464 16465, merged 16465 16467, enqueued 16470 16471, failed 16703. The repository
holds the recorded outcomes only, so the facts and GitHub exchanges behind each are built here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.merge_rows import (
    merge_row,
    repo_merged_event,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubMode,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_merge_gate_compute import (
    HandlerPrLandingMergeGate,
)
from omnimarket.nodes.node_pr_landing_merge_gate_compute.models.model_landing_merge_gate import (
    EnumLandingMergeRefusal,
    ModelLandingLabProof,
    ModelLandingMergeGateRequest,
    ModelLandingMergeGateResult,
    ModelLandingMergeMemo,
)
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    FakeGithubLandingTransport,
    load_scenario,
)

pytestmark = pytest.mark.unit

_CORRELATION = UUID("00000000-0000-4000-8000-000000027676")
_HEAD = "0602197a367e310761feb68d2425f24ce040cad4"
_NOW = "2026-12-14T05:41:06Z"
_PROVED = ModelLandingLabProof(read=True, heads_named=(_HEAD,))


def _gate(**facts: object) -> ModelLandingMergeGateResult:
    values: dict[str, object] = {
        "correlation_id": _CORRELATION,
        "subject": "omnimarket#3538",
        "head_sha": _HEAD,
        "now": _NOW,
        "tick": 16464,
        "refusal_key": "key-1",
        "lab_proof": _PROVED,
        **facts,
    }
    return HandlerPrLandingMergeGate().handle(
        ModelLandingMergeGateRequest.model_validate(values)
    )


@pytest.mark.parametrize(
    ("tick", "facts", "refusal", "detail"),
    [
        (
            16464,
            {"lab_proof": ModelLandingLabProof(read=True)},
            EnumLandingMergeRefusal.LAB_LINE,
            "no Lab line names a head",
        ),
        (
            16465,
            {"strict_base": "r:dev", "merged_bases": ("r:dev",)},
            EnumLandingMergeRefusal.STRICT_BASE,
            "one merge per tick",
        ),
        (
            16465,
            {"criteria_hold": "OMN-1: CRITERIA_DRIFT: AC2"},
            EnumLandingMergeRefusal.CRITERIA,
            "CRITERIA_DRIFT",
        ),
        (
            16465,
            {
                "memo": ModelLandingMergeMemo(
                    key="key-1", detail="held", at=_NOW, tick=16464
                )
            },
            EnumLandingMergeRefusal.MEMOIZED,
            "held [unchanged-since-tick-16464]",
        ),
    ],
    ids=["lab-line-16464", "strict-16465", "criteria-16465", "memo-16465"],
)
def test_merge_deferred_by_a_hold(
    tick: int,
    facts: dict[str, object],
    refusal: EnumLandingMergeRefusal,
    detail: str,
) -> None:
    result = _gate(tick=tick, **facts)
    assert not result.merge
    assert result.refusal is refusal
    assert detail in result.detail


@pytest.mark.parametrize(
    "facts",
    [
        {"lab_proof": ModelLandingLabProof(read=False)},
        {"criteria_hold": "criteria check not run: exit 1"},
    ],
)
def test_merge_refusal_of_an_unread_fact_is_not_kept(facts: dict[str, object]) -> None:
    assert _gate(**facts).remember is None


def test_merge_refusal_that_was_read_is_kept_and_expires() -> None:
    kept = _gate(lab_proof=ModelLandingLabProof(read=True)).remember
    assert kept is not None
    assert _gate(memo=kept).refusal is EnumLandingMergeRefusal.MEMOIZED
    assert _gate(memo=kept, refusal_key="key-2").merge
    assert _gate(memo=kept, now="2026-12-14T06:41:06Z").merge


async def _write(scenario: str, mode: EnumPrLandingGithubMode):  # type: ignore[no-untyped-def]
    recorded = load_scenario(scenario)
    command = ModelPrLandingGithubRequest.model_validate(
        {
            **recorded.command,
            "correlation_id": _CORRELATION,
            "operation": recorded.operation,
            "mode": mode,
        }
    )
    transport = FakeGithubLandingTransport.for_scenario(scenario)
    return await HandlerPrLandingGithubEffect(transport).handle(command)


@pytest.mark.parametrize(
    ("ticks", "scenario", "outcome"),
    [
        ((16465, 16467), "arm_auto_merge_clean_merges", "merged"),
        ((16470, 16471), "enqueue_200", "enqueued"),
        ((16703,), "arm_auto_merge_refused_merge_queue", "failed"),
    ],
    ids=["merged", "enqueued", "failed"],
)
async def test_merge_at_head_folds_to_the_recorded_outcome(
    ticks: tuple[int, ...], scenario: str, outcome: str
) -> None:
    for tick in ticks:
        assert _gate(tick=tick).merge
        row = merge_row(await _write(scenario, EnumPrLandingGithubMode.ENFORCE))
        assert (row.kind, row.outcome) == ("merge", outcome)


async def test_merge_event_is_built_for_a_merge_at_head_only() -> None:
    at = datetime(2026, 12, 14, tzinfo=UTC)
    merged = await _write(
        "arm_auto_merge_clean_merges", EnumPrLandingGithubMode.ENFORCE
    )
    event = repo_merged_event(merged, at)
    assert event is not None
    assert (event.base, event.merge_sha, event.source) == (
        "dev",
        "1" * 40,
        "landing_pass",
    )
    queued = await _write("enqueue_200", EnumPrLandingGithubMode.ENFORCE)
    assert repo_merged_event(queued, at) is None
    shadow = await _write(
        "arm_auto_merge_clean_merges", EnumPrLandingGithubMode.DRY_RUN
    )
    assert repo_merged_event(shadow, at) is None
    assert merge_row(shadow).outcome == "deferred"
