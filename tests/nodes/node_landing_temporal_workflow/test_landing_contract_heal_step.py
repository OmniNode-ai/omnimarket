# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass calls the contract heal node after the controller tick (OMN-27684)."""

from __future__ import annotations

import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.nodes.node_landing_temporal_workflow.handlers.temporal_landing_pass import (
    WORKFLOW_NAME,
    LandingPassStepActivity,
    LandingPassWorkflow,
)
from omnimarket.nodes.node_landing_temporal_workflow.models import (
    ModelLandingPassPlan,
    ModelLandingPassResult,
)
from omnimarket.nodes.node_landing_temporal_workflow.runtime_landing_temporal import (
    build_controller_plan,
    contract_config,
)

pytestmark = pytest.mark.unit

PY = sys.executable
HEAL = (
    "omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal_pass"
)


def test_controller_plan_names_the_contract_heal_step() -> None:
    cfg = contract_config()
    plan = build_controller_plan(cfg)
    assert plan.steps.contract_heal == ("{python}", "-m", HEAL, "heal-step")
    # the step only starts a detached run, so it needs no limit of its own: the pass tries it once
    assert plan.step_max_attempts == 1


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


def _script(tmp_path: Path, name: str, body: str) -> tuple[str, ...]:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return (PY, str(path))


@pytest.mark.parametrize(
    ("body", "answer"),
    [
        ('print(\'{"status": "started"}\')\n', '{"status": "started"}'),
        ("raise SystemExit(3)\n", "error: "),
    ],
    ids=["runs", "fails"],
)
async def test_pass_runs_the_heal_step_and_its_failure_never_fails_the_pass(
    env: WorkflowEnvironment, tmp_path: Path, body: str, answer: str
) -> None:
    decide = _script(tmp_path, "decide.py", 'print(\'{"status": "OK", "tick": 7}\')\n')
    plan = ModelLandingPassPlan.model_validate(
        {
            "steps": {
                "decide": decide,
                "act": decide,
                "contract_heal": _script(tmp_path, "heal.py", body),
            },
            "step_max_attempts": 1,
        }
    )
    queue = f"heal-{uuid.uuid4()}"
    activity = LandingPassStepActivity({})
    async with Worker(
        env.client,
        task_queue=queue,
        workflows=[LandingPassWorkflow],
        activities=[activity.landing_pass_step],
    ):
        raw = await env.client.execute_workflow(
            WORKFLOW_NAME, plan.model_dump_json(), id=queue, task_queue=queue
        )
    result = ModelLandingPassResult.model_validate_json(str(raw))
    assert result.contract_heal.startswith(answer)
    assert result.decision.status == "OK"
