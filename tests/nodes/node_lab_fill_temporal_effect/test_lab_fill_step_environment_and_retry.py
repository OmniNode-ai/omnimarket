# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two recorded failures of the lab fill's scheduled runs, held as tests.

Recorded on the lab Temporal server, workflow type LabFillWorkflow, 46 runs from 2026-12-08T23:00Z:
- 40 runs: plan step exited 69, ``REFUSED reason=work-source:integration-ledger detail=FileNotFoundError``. The step
  processes inherit the worker unit's environment, which sets no ``ONEX_SKILL_OVERLAY_ROOTS`` for the lab-fill overlay, so
  the tick loaded the repository overlay's live work sources, none of which exist on the host.
- 5 runs (the first at 2026-12-08T23:00Z, age=218 against a bound of 180): plan step exited 69,
  ``REFUSED reason=pool-snapshot`` (the snapshot record older than its bound). The snapshot unit refreshes every 60 s and
  a pass takes about 36 s, so a missed pass leaves the record stale for minutes; the retry waited 10 s.
"""

from __future__ import annotations

import sys
from datetime import timedelta

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lab_fill_temporal
from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
    ModelLabFillTemporalPlan,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    schedule_execution_timeout,
)

ROOTS = "/lab/overlay-roots:/lab/shared-overlays"
SNAPSHOT_REFRESH_SECONDS = 60
SNAPSHOT_PASS_SECONDS = 40


def _plan(overlay_roots: str = ROOTS) -> ModelLabFillTemporalPlan:
    return runtime_lab_fill_temporal.build_plan(
        runtime_lab_fill_temporal.load_config(),
        task_queue="q",
        python=sys.executable,
        registry_root="/omni",
        overlay_roots=overlay_roots,
    )


def test_both_steps_get_the_overlay_roots_the_tick_unit_carries() -> None:
    assert _plan().step_env["ONEX_SKILL_OVERLAY_ROOTS"] == ROOTS


def test_a_plan_without_overlay_roots_is_refused_at_build_time() -> None:
    with pytest.raises(ValueError, match="overlay"):
        _plan(overlay_roots="")


def test_the_schedule_verb_requires_overlay_roots() -> None:
    with pytest.raises(SystemExit):
        runtime_lab_fill_temporal.main(["schedule", "--registry-root", "/omni"])


def test_the_retry_outlasts_a_missed_snapshot_pass_and_fits_the_execution_timeout() -> (
    None
):
    plan = _plan()
    waits = [plan.retry_initial_seconds * 2**n for n in range(plan.max_attempts - 1)]
    assert plan.max_attempts >= 3
    # the first wait alone spans one missed snapshot pass (refresh interval plus a pass)
    assert waits[0] >= SNAPSHOT_REFRESH_SECONDS + SNAPSHOT_PASS_SECONDS
    # worst case: every attempt of both steps runs to its activity timeout, plus the waits
    cfg = runtime_lab_fill_temporal.load_config()
    every = timedelta(seconds=int(str(cfg["interval_seconds"])))
    plan_step_budget = (
        sum(waits) + plan.max_attempts * 120
    )  # a refused plan exits in seconds
    assert timedelta(seconds=plan_step_budget) < schedule_execution_timeout(every)
