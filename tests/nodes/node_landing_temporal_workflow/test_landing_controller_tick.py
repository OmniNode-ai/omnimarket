# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller's tick as one step of the landing pass (OMN-27594).

The controller is installed on a lab host by its own installer, which writes the tick command (argument vector,
environment, working directory, the steps that run before it). The ``controller-tick`` step runs that command once per
step key and answers the tick's receipt as the pass's decision; a schedule starts one pass every interval. The fake
controller below stands in for the real one: it records what it was run with and writes one receipt.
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
from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleOverlapPolicy,
)
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.nodes.node_landing_temporal_workflow.handlers.handler_controller_tick import (
    HandlerLandingControllerTickAnswer,
)
from omnimarket.nodes.node_landing_temporal_workflow.handlers.temporal_landing_pass import (
    WORKFLOW_NAME,
    LandingPassStepActivity,
    LandingPassWorkflow,
)
from omnimarket.nodes.node_landing_temporal_workflow.models import (
    ModelLandingControllerTickReading,
    ModelLandingPassResult,
)
from omnimarket.nodes.node_landing_temporal_workflow.runtime_landing_temporal import (
    build_controller_plan,
    contract_config,
    create_controller_schedule,
)

pytestmark = pytest.mark.unit

PY = sys.executable
NODE = "omnimarket.nodes.node_landing_temporal_workflow"

FAKE_CONTROLLER = """
import json, os, sys
from pathlib import Path
log = Path(os.environ["FAKE_TICK_LOG"])
with log.open("a", encoding="utf-8") as fh:
    fh.write("tick " + json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(),
                                   "chain": os.environ.get("LANDING_TICK_CHAIN_WALL_S"),
                                   "worker_only": os.environ.get("WORKER_ONLY"),
                                   "from_file": os.environ.get("FROM_ENV_FILE"),
                                   "both": os.environ.get("IN_BOTH")}) + "\\n")
state = Path(sys.argv[sys.argv.index("--state-dir") + 1])
state.mkdir(parents=True, exist_ok=True)
receipts = state / "ticks.jsonl"
n = len(receipts.read_text(encoding="utf-8").splitlines()) + 1 if receipts.exists() else 1
receipts.open("a", encoding="utf-8").write(json.dumps({
    "tick": 100 + n, "ts": "2026-12-15T20:00:00Z", "status": os.environ.get("FAKE_STATUS", "OK"),
    "actions": {"merge": 2, "update_branch": 1}, "performed": [{"kind": "merge"}, {"kind": "merge"}],
}) + "\\n")
raise SystemExit(int(os.environ.get("FAKE_EXIT", "0")))
"""

FAKE_BEFORE = """
import os, sys
from pathlib import Path
Path(os.environ["FAKE_TICK_LOG"]).open("a", encoding="utf-8").write("before\\n")
raise SystemExit(int(os.environ.get("FAKE_BEFORE_EXIT", "0")))
"""


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A tick command as the installer writes it, for the fake controller."""
    controller = tmp_path / "landing_controller.py"
    controller.write_text(FAKE_CONTROLLER, encoding="utf-8")
    before = tmp_path / "before.py"
    before.write_text(FAKE_BEFORE, encoding="utf-8")
    log = tmp_path / "tick.log"
    state = tmp_path / "state"
    workdir = tmp_path / "registry"
    workdir.mkdir()
    command = {
        "argv": [PY, str(controller), "tick", "--state-dir", str(state)],
        "env": {
            "PATH": os.environ["PATH"],
            "FAKE_TICK_LOG": str(log),
            "LANDING_TICK_CHAIN_WALL_S": "0",
        },
        "cwd": str(workdir),
        "state_dir": str(state),
        "stdout": str(state / "landing-controller.out.log"),
        "stderr": str(state / "landing-controller.err.log"),
        "interval_s": 300,
        "before": [[PY, str(before)]],
    }
    path = tmp_path / "tick_command.json"
    path.write_text(json.dumps(command), encoding="utf-8")
    monkeypatch.setenv("ONEX_LANDING_CONTROLLER_TICK_COMMAND", str(path))
    monkeypatch.setenv("ONEX_LANDING_PASS_STEP_STATE_DIR", str(tmp_path / "steps"))
    monkeypatch.setenv("WORKER_ONLY", "the worker's own variable")
    return {
        "command": path,
        "log": log,
        "state": state,
        "workdir": workdir,
        "tmp": tmp_path,
    }


def _edit(path: Path, **changes: Any) -> None:
    command = json.loads(path.read_text(encoding="utf-8"))
    command.update(changes)
    path.write_text(json.dumps(command), encoding="utf-8")


def _tick(step_key: str = "pass/r1/decide") -> subprocess.CompletedProcess[str]:
    step = {
        "step": "decide",
        "step_key": step_key,
        "workflow_id": "pass",
        "run_id": "r1",
    }
    return subprocess.run(
        [PY, "-m", NODE, "controller-tick"],
        input=json.dumps(step),
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ),
        timeout=120,
    )


def _log(installed: dict[str, Path]) -> list[str]:
    return installed["log"].read_text(encoding="utf-8").splitlines()


def test_controller_tick_runs_the_installed_tick_after_its_before_steps(
    installed: dict[str, Path],
) -> None:
    proc = _tick()
    assert proc.returncode == 0, proc.stderr
    answer = json.loads(proc.stdout.splitlines()[-1])
    assert answer["status"] == "OK"
    assert "tick=101" in answer["detail"]
    assert "exit=0" in answer["detail"]
    assert "merge=2" in answer["detail"]
    assert "performed=2" in answer["detail"]
    lines = _log(installed)
    assert lines[0] == "before"
    ran = json.loads(lines[1].removeprefix("tick "))
    assert ran["argv"] == ["tick", "--state-dir", str(installed["state"])]
    # The tick runs with the environment and working directory its installer declared, never the worker's own.
    assert ran["cwd"] == str(installed["workdir"])
    assert ran["chain"] == "0"
    assert ran["worker_only"] is None


def test_controller_tick_repeat_delivery_runs_one_tick(
    installed: dict[str, Path],
) -> None:
    first = _tick()
    again = _tick()
    assert first.returncode == 0, first.stderr
    assert first.stdout == again.stdout
    assert sum(1 for line in _log(installed) if line.startswith("tick ")) == 1


def test_controller_tick_without_an_install_answers_and_runs_nothing(
    installed: dict[str, Path],
) -> None:
    installed["command"].unlink()
    proc = _tick()
    assert proc.returncode == 0, proc.stderr
    assert (
        json.loads(proc.stdout.splitlines()[-1])["status"] == "controller_not_installed"
    )
    assert not installed["log"].exists()


def test_controller_tick_that_exits_non_zero_is_answered_not_retried(
    installed: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(
        installed["command"],
        env={**json.loads(installed["command"].read_text())["env"], "FAKE_EXIT": "3"},
    )
    proc = _tick()
    assert proc.returncode == 0, proc.stderr
    answer = json.loads(proc.stdout.splitlines()[-1])
    assert answer["status"] == "tick_exit_3"
    assert "tick=101" in answer["detail"]


def test_controller_tick_runs_even_when_a_before_step_fails(
    installed: dict[str, Path],
) -> None:
    _edit(
        installed["command"],
        env={
            **json.loads(installed["command"].read_text())["env"],
            "FAKE_BEFORE_EXIT": "1",
        },
    )
    proc = _tick()
    assert proc.returncode == 0, proc.stderr
    answer = json.loads(proc.stdout.splitlines()[-1])
    assert answer["status"] == "OK"
    assert "before_failed=1" in answer["detail"]
    assert any(line.startswith("tick ") for line in _log(installed))


def test_controller_tick_answer_cases() -> None:
    handler = HandlerLandingControllerTickAnswer()
    no_receipt = handler.handle(
        ModelLandingControllerTickReading(exit_code=1, receipt_json="")
    )
    assert no_receipt.status == "tick_exit_1"
    assert "no new receipt" in no_receipt.detail
    unknown = handler.handle(
        ModelLandingControllerTickReading(
            exit_code=0,
            receipt_json=json.dumps(
                {"tick": 7, "status": "UNKNOWN", "refusal": "TICK-DEADLINE"}
            ),
        )
    )
    assert unknown.status == "UNKNOWN"
    assert "refusal=TICK-DEADLINE" in unknown.detail


def test_controller_plan_runs_one_tick_per_pass_and_never_acts() -> None:
    cfg = contract_config()
    plan = build_controller_plan(cfg)
    # The schedule keeps this plan: it names no checkout, the serving worker fills in its interpreter (OMN-28211).
    assert plan.steps.decide == ("{python}", "-m", NODE, "controller-tick")
    assert plan.act_enabled is False
    # A failed tick is the next scheduled pass's to retry, never a second tick inside this one.
    assert plan.step_max_attempts == 1
    tick = cfg["controller_tick"]
    # The step outlives the controller's own deadline, so the controller ends a stuck tick itself.
    assert plan.step_timeout_seconds > 1500
    assert int(tick["execution_timeout_seconds"]) > plan.step_timeout_seconds
    assert int(tick["interval_seconds"]) == 300


class _ScheduleClient:
    """The test server has no schedule service: this client keeps the schedule as given to Temporal."""

    def __init__(self) -> None:
        self.schedules: dict[str, Schedule] = {}

    async def create_schedule(self, schedule_id: str, schedule: Schedule) -> None:
        self.schedules[schedule_id] = schedule


async def test_controller_schedule_starts_one_pass_every_interval_and_skips_overlap() -> (
    None
):
    cfg = contract_config()
    client = _ScheduleClient()
    outcome = await create_controller_schedule(client, cfg, task_queue="q", paused=True)
    assert outcome == "created"
    schedule = client.schedules[str(cfg["controller_tick"]["schedule_id"])]
    action = schedule.action
    assert isinstance(action, ScheduleActionStartWorkflow)
    assert action.workflow == WORKFLOW_NAME
    assert action.task_queue == "q"
    assert action.execution_timeout == timedelta(
        seconds=int(cfg["controller_tick"]["execution_timeout_seconds"])
    )
    assert schedule.spec.intervals[0].every == timedelta(seconds=300)
    assert schedule.policy.overlap is ScheduleOverlapPolicy.SKIP
    assert schedule.state.paused is True


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


async def test_landing_pass_runs_the_controller_tick_as_its_one_activity(
    env: WorkflowEnvironment, installed: dict[str, Path]
) -> None:
    queue = f"lc-{uuid.uuid4().hex[:8]}"
    plan = build_controller_plan(contract_config())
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
    assert result.acted == ()
    assert sum(1 for line in _log(installed) if line.startswith("tick ")) == 1


def test_controller_tick_loads_the_named_env_files_under_its_own_environment(
    installed: dict[str, Path],
) -> None:
    """The host's store login stays in its own file: the step reads it at run time, and a variable the command
    itself declares wins over the file's."""
    env_file = installed["tmp"] / "host.env"
    env_file.write_text(
        "# the host env file\nexport FROM_ENV_FILE='loaded'\nIN_BOTH=file\n",
        encoding="utf-8",
    )
    command = json.loads(installed["command"].read_text(encoding="utf-8"))
    _edit(
        installed["command"],
        env={**command["env"], "IN_BOTH": "command"},
        env_files=[str(env_file), str(installed["tmp"] / "absent.env")],
    )
    proc = _tick()
    assert proc.returncode == 0, proc.stderr
    ran = json.loads(
        next(line for line in _log(installed) if line.startswith("tick ")).removeprefix(
            "tick "
        )
    )
    assert ran["from_file"] == "loaded"
    assert ran["both"] == "command"
