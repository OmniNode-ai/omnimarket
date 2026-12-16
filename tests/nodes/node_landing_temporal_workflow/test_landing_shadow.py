# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing shadow compare handler: one recorded snapshot, the shadow decision against the live decide function.

The handler is fed the same facts the live decide function reads; a forced difference is named, never hidden.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.models.landing_decision import (
    EnumLandingCi,
    EnumLandingPrState,
    EnumLandingRedClass,
    ModelLandingFacts,
    ModelLandingPrFacts,
)
from omnimarket.nodes.node_landing_temporal_workflow.handlers.handler_landing_shadow_compare import (
    HandlerLandingShadowCompare,
    build_report,
)
from omnimarket.nodes.node_landing_temporal_workflow.handlers.temporal_landing_pass import (
    LandingShadowStepActivity,
    LandingShadowWorkflow,
    start_shadow,
)
from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_shadow import (
    ModelLandingShadowPlan,
    ModelLandingShadowReport,
    ModelLandingShadowTickAnswer,
    ModelLandingShadowTickRequest,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)

pytestmark = pytest.mark.unit

T = datetime(2026, 1, 1, tzinfo=UTC)
PR = ModelLandingPrFacts.model_validate(
    {
        "pr": "OmniNode-ai/omnimemory#714",
        "head_sha": "b" * 40,
        "state": EnumLandingPrState.OPEN,
        "ci": EnumLandingCi.RED,
        "red_class": EnumLandingRedClass.PRODUCT,
        "red_checks": ("unit",),
        "created_at": T,
    }
)
FACTS = ModelLandingFacts(
    tick=1, observed_at=datetime(2026, 11, 11, 2, 0, tzinfo=UTC), prs=(PR,)
)
FACTS_JSON = FACTS.model_dump_json()


def test_landing_shadow_matches_the_live_decide_function() -> None:
    """The shadow handler recomputes actions and they match the live decide_landing output."""
    expected_actions = tuple(
        f"{a.kind.value}:{a.subject}" for a in decide_landing(FACTS).actions
    )
    request = ModelLandingShadowTickRequest(tick=1, facts_json=FACTS_JSON)
    answer = HandlerLandingShadowCompare().handle(request)

    assert answer.tick == 1
    assert answer.match is True
    assert answer.shadow_actions == expected_actions
    assert answer.live_source == "recomputed"
    assert answer.only_shadow == ()
    assert answer.only_live == ()


def test_landing_shadow_names_a_forced_difference() -> None:
    """When live_actions are recorded and differ from shadow, the answer names the difference."""
    request = ModelLandingShadowTickRequest(
        tick=2,
        facts_json=FACTS_JSON,
        live_actions=("merge:OmniNode-ai/omnimemory#999",),
    )
    answer = HandlerLandingShadowCompare().handle(request)

    assert answer.tick == 2
    assert answer.match is False
    assert answer.live_source == "recorded"
    assert answer.only_live == ("merge:OmniNode-ai/omnimemory#999",)
    # only_shadow contains shadow actions not in live_actions
    assert set(answer.only_shadow) == set(answer.shadow_actions) - {
        "merge:OmniNode-ai/omnimemory#999"
    }


def test_landing_shadow_report_counts_matches_and_names_each_difference() -> None:
    """build_report aggregates six tick answers: five matching, one forced different."""
    expected_actions = tuple(
        f"{a.kind.value}:{a.subject}" for a in decide_landing(FACTS).actions
    )

    # Five matching answers
    matching_answers = [
        ModelLandingShadowTickAnswer(
            tick=i,
            match=True,
            shadow_actions=expected_actions,
            live_actions=expected_actions,
            only_shadow=(),
            only_live=(),
            live_source="recomputed",
        )
        for i in range(1, 6)
    ]

    # One forced different answer
    forced_answer = ModelLandingShadowTickAnswer(
        tick=6,
        match=False,
        shadow_actions=expected_actions,
        live_actions=("merge:OmniNode-ai/omnimemory#999",),
        only_shadow=tuple(
            a for a in expected_actions if a != "merge:OmniNode-ai/omnimemory#999"
        ),
        only_live=("merge:OmniNode-ai/omnimemory#999",),
        live_source="recorded",
    )

    all_answers = [*matching_answers, forced_answer]
    report = build_report(all_answers)

    assert report.ticks == 6
    assert report.matched == 5
    assert len(report.differing) == 1
    assert report.differing[0].tick == 6


# ---- six ticks as a Temporal workflow, every tick a real step process ------------------------------------------


NODE = "omnimarket.nodes.node_landing_temporal_workflow"


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


async def _run_shadow(
    env: WorkflowEnvironment, snapshot: Path, ticks: int
) -> ModelLandingShadowReport:
    plan = ModelLandingShadowPlan(
        step=(sys.executable, "-m", NODE, "shadow-tick"),
        snapshot_path=str(snapshot),
        ticks=ticks,
    )
    async with Worker(
        env.client,
        task_queue="q",
        workflows=[LandingShadowWorkflow],
        activities=[LandingShadowStepActivity(dict(os.environ)).landing_shadow_step],
    ):
        started = await start_shadow(
            env.client, plan, workflow_id="shadow", task_queue="q"
        )
        assert started.started
        raw = await env.client.get_workflow_handle("shadow").result()
    return ModelLandingShadowReport.model_validate_json(str(raw))


async def test_landing_shadow_workflow_decides_six_ticks_and_all_match(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(FACTS_JSON, encoding="utf-8")
    report = await _run_shadow(env, snapshot, 6)
    assert (report.ticks, report.matched, report.differing) == (6, 6, ())


async def test_landing_shadow_workflow_reports_a_forced_difference(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(
        json.dumps(
            {
                "facts": json.loads(FACTS_JSON),
                "live_actions": ["merge:OmniNode-ai/omnimemory#999"],
            }
        ),
        encoding="utf-8",
    )
    report = await _run_shadow(env, snapshot, 6)
    assert report.ticks == 6
    assert report.matched == 0
    assert [d.tick for d in report.differing] == [1, 2, 3, 4, 5, 6]
    assert report.differing[0].only_live == ("merge:OmniNode-ai/omnimemory#999",)


def test_landing_shadow_plan_refuses_fewer_than_six_ticks() -> None:
    with pytest.raises(ValueError, match="greater than or equal to 6"):
        ModelLandingShadowPlan(step=("x",), snapshot_path="s", ticks=5)
