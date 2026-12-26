# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20497 AC8: a red left only by a stale summary gets one rerun, not a fix worker."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingCi,
    EnumLandingPrState,
    EnumLandingRedClass,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
    ModelLandingPrFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    ModelLandingControllerState,
)

PR = "acme/plugins#1"
HEAD = "a" * 40
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
BEFORE, SUMMARY_AT, AFTER = (
    "2026-01-01T10:00:00Z",
    "2026-01-01T10:05:00Z",
    "2026-01-01T10:09:00Z",
)

Rows = tuple[tuple[str, str, str, str], ...]


def _row(name: str, conclusion: str, at: str = BEFORE) -> tuple[str, str, str, str]:
    return (name, "completed", conclusion, at)


SUMMARY_RED = _row("CI Summary", "failure", SUMMARY_AT)
INPUT_PASSED_LATER: Rows = (_row("deploy-gate", "success", AFTER), SUMMARY_RED)
INPUT_CANCELLED: Rows = (_row("dep-health / scan", "cancelled"), SUMMARY_RED)


def _kinds(
    runs: Rows,
    red: tuple[str, ...] = ("CI Summary",),
    state: ModelLandingControllerState | None = None,
    *,
    merge_queue: bool = False,
    tick: int = 1,
) -> tuple[list[str], ModelLandingControllerState]:
    pr = ModelLandingPrFacts(
        pr=PR,
        head_sha=HEAD,
        state=EnumLandingPrState.OPEN,
        ci=EnumLandingCi.RED,
        red_class=EnumLandingRedClass.PRODUCT,
        red_checks=red,
        ci_runs=runs,
        merge_queue=merge_queue,
        created_at=NOW,
    )
    decision = decide_landing(
        ModelLandingFacts(
            tick=tick,
            observed_at=NOW,
            state=state or ModelLandingControllerState(),
            prs=(pr,),
        )
    )
    return [a.kind.value for a in decision.actions], decision.next_state


RERUN = [EnumLandingActionKind.RERUN.value]
WORKER = [EnumLandingActionKind.DISPATCH_WORKER.value]


@pytest.mark.unit
@pytest.mark.parametrize("runs", [INPUT_PASSED_LATER, INPUT_CANCELLED])
@pytest.mark.parametrize("merge_queue", [False, True])
def test_stale_summary_gets_rerun_not_worker(runs: Rows, merge_queue: bool) -> None:
    assert _kinds(runs, merge_queue=merge_queue)[0] == RERUN


@pytest.mark.unit
def test_stale_summary_gets_rerun_not_worker_only_once_per_head() -> None:
    first, state = _kinds(INPUT_PASSED_LATER)
    second, _ = _kinds(INPUT_PASSED_LATER, state=state, tick=2)
    assert (first, second) == (RERUN, WORKER)


@pytest.mark.unit
def test_stale_summary_gets_rerun_not_worker_leaves_a_real_red_to_a_worker() -> None:
    rows: Rows = (_row("unit", "failure"), *INPUT_PASSED_LATER)
    assert _kinds(rows, ("CI Summary", "unit"))[0] == WORKER


@pytest.mark.unit
def test_stale_summary_gets_rerun_not_worker_leaves_a_summary_own_red_to_a_worker() -> (
    None
):
    rows: Rows = (_row("Lint", "success"), SUMMARY_RED)
    assert _kinds(rows)[0] == WORKER
