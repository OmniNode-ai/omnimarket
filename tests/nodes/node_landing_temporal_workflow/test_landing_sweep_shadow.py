# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The superseded-run sweep node as a shadow activity beside the controller tick (OMN-27690).

The pass runs the controller tick, then the sweep node in dry run over the request the controller wrote for that tick.
The record names the tick and each row's kind and outcome. The controller stays the one that acts: the shadow cancels
nothing and a shadow that fails never fails the pass.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.container import ModelONEXContainer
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
from omnimarket.nodes.node_superseded_run_sweep_effect import HandlerSupersededRunSweep
from omnimarket.nodes.node_superseded_run_sweep_effect.models import (
    ModelSupersededRunSweepStepRequest,
    ModelSweepRun,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.protocols import (
    ProtocolSweepRunner,
    ProtocolSweepToken,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.runtime_sweep_shadow import (
    shadow_settings,
)

pytestmark = pytest.mark.unit

PY = sys.executable
NODE = "omnimarket.nodes.node_landing_temporal_workflow"
SWEEP_NODE = "omnimarket.nodes.node_superseded_run_sweep_effect.runtime_sweep_shadow"
HEADS = {"example/alpha": (("alpha#1", "a" * 40),)}


class _FailingRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    async def run(
        self, repo: str, timeout_s: float, *, dry_run: bool = False
    ) -> ModelSweepRun:
        self.calls.append((repo, dry_run))
        return ModelSweepRun(failure="rc=1", elapsed_s=0.1)


class _Token:
    async def token(self) -> str:
        return "not-a-real-token"


async def test_shadow_runs_the_sweep_node_dry_and_records_kind_and_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _FailingRunner()
    container = ModelONEXContainer()
    services: dict[type[Any], Any] = {
        ProtocolSweepRunner: runner,
        ProtocolSweepToken: _Token(),
    }
    monkeypatch.setattr(container, "get_service_optional", services.get)
    sweeper = HandlerSupersededRunSweep(container)
    record = await sweeper.shadow(
        ModelSupersededRunSweepStepRequest(
            correlation_id=uuid.uuid4(), tick=16600, heads=HEADS, budget_s=10.0
        )
    )
    assert runner.calls == [("example/alpha", True)], "the shadow must cancel nothing"
    assert record.tick == 16600
    assert record.status == "ran"
    assert record.dry_run is True
    assert [(r.kind, r.outcome) for r in record.rows] == [
        ("superseded_run_sweep", "error")
    ]


def test_controller_plan_names_the_sweep_shadow_step_beside_the_tick() -> None:
    cfg = contract_config()
    plan = build_controller_plan(cfg)
    assert plan.steps.decide == ("{python}", "-m", NODE, "controller-tick")
    assert plan.steps.sweep_shadow == ("{python}", "-m", SWEEP_NODE, "shadow-step")
    assert shadow_settings()["tick_command"] == cfg["controller_tick"]["tick_command"]
    assert plan.act_enabled is False
    tick = cfg["controller_tick"]
    assert plan.sweep_shadow_timeout_seconds is not None
    assert int(tick["execution_timeout_seconds"]) > (
        plan.step_timeout_seconds + plan.sweep_shadow_timeout_seconds
    )


def _installed(tmp_path: Path, request_tick: int) -> dict[str, str]:
    """A tick command whose state directory holds the controller's sweep request (no repository: no network)."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "superseded-sweep-request.json").write_text(
        json.dumps({"tick": request_tick, "heads": {}}), encoding="utf-8"
    )
    command = tmp_path / "tick_command.json"
    command.write_text(
        json.dumps(
            {
                "argv": [PY, "-c", "pass"],
                "env": {"PATH": os.environ["PATH"]},
                "cwd": str(tmp_path),
                "state_dir": str(state),
            }
        ),
        encoding="utf-8",
    )
    return {
        "ONEX_LANDING_CONTROLLER_TICK_COMMAND": str(command),
        "HOME": str(tmp_path),
    }


def _shadow(env: dict[str, str], tick: int) -> dict[str, Any]:
    step = {
        "step": "sweep_shadow",
        "step_key": "pass/r1/sweep_shadow",
        "workflow_id": "pass",
        "run_id": "r1",
        "tick": tick,
    }
    proc = subprocess.run(
        [PY, "-m", SWEEP_NODE, "shadow-step"],
        input=json.dumps(step),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **env},
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    return dict(json.loads(proc.stdout.splitlines()[-1]))


@pytest.mark.parametrize(
    ("request_tick", "status"), [(101, "ran"), (100, "not_run")], ids=["same", "older"]
)
def test_shadow_step_records_only_the_request_of_its_own_tick(
    tmp_path: Path, request_tick: int, status: str
) -> None:
    env = _installed(tmp_path, request_tick)
    answer = _shadow(env, 101)
    assert (answer["tick"], answer["status"]) == (101, status)
    record_file = tmp_path / str(shadow_settings()["record_file"])
    assert (
        json.loads(record_file.read_text(encoding="utf-8").splitlines()[-1]) == answer
    )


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


DECIDE = 'print(\'{"status": "OK", "tick": 101}\')\n'
SHADOW = (
    "import json, sys\n"
    "step = json.loads(sys.stdin.read())\n"
    'print(json.dumps({"tick": step["tick"], "step_key": step["step_key"], "status": "ran",\n'
    '    "rows": [{"kind": "superseded_run_sweep", "outcome": "skipped"}]}))\n'
)


@pytest.mark.parametrize(
    ("shadow", "status"),
    [(SHADOW, "ran"), ("raise SystemExit(1)\n", "error")],
    ids=["records", "failure-leaves-the-pass"],
)
async def test_pass_runs_the_shadow_activity_after_the_tick(
    env: WorkflowEnvironment, tmp_path: Path, shadow: str, status: str
) -> None:
    base = build_controller_plan(contract_config())
    plan = ModelLandingPassPlan.model_validate(
        {
            **base.model_dump(),
            "steps": {
                **base.steps.model_dump(),
                "decide": _script(tmp_path, "decide.py", DECIDE),
                "sweep_shadow": _script(tmp_path, "shadow.py", shadow),
            },
        }
    )
    queue = f"lc-{uuid.uuid4().hex[:8]}"
    async with Worker(
        env.client,
        task_queue=queue,
        workflows=[LandingPassWorkflow],
        activities=[LandingPassStepActivity(dict(os.environ)).landing_pass_step],
    ):
        raw = await env.client.execute_workflow(
            WORKFLOW_NAME,
            plan.model_dump_json(),
            id=f"lc-{uuid.uuid4().hex[:8]}",
            task_queue=queue,
            execution_timeout=timedelta(minutes=40),
        )
    result = ModelLandingPassResult.model_validate_json(str(raw))
    assert result.decision.status == "OK"
    assert result.sweep_shadow is not None
    assert (result.sweep_shadow.tick, result.sweep_shadow.status) == (101, status)
