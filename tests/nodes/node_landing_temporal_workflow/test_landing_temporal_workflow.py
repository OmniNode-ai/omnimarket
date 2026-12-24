# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass as a Temporal workflow, against Temporal's time-skipping test server.

Every step runs a real process: this node's own step verbs, with the decide command and the act command pointed at a
recorded stand-in (``fake_landing_node.py``) that logs each call. Counting the logged keys is how each test sees that a
step ran once. One test runs the decide verb through the real bus tick node on its in-memory backend.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from temporalio.client import Client, WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.nodes.node_landing_temporal_workflow.handlers import (
    HandlerLandingPassActGuard,
)
from omnimarket.nodes.node_landing_temporal_workflow.handlers.temporal_landing_pass import (
    PASS_RUNNING,
    LandingPassStepActivity,
    LandingPassWorkflow,
    start_pass,
)
from omnimarket.nodes.node_landing_temporal_workflow.models import (
    EnumLandingPassActOutcome,
    ModelLandingPassActGuardRequest,
    ModelLandingPassPlan,
    ModelLandingPassResult,
)
from omnimarket.nodes.node_landing_temporal_workflow.runtime_landing_temporal import (
    build_plan,
    contract_config,
)

pytestmark = pytest.mark.unit

PY = sys.executable
FAKE = str(Path(__file__).with_name("fake_landing_node.py"))
NODE = "omnimarket.nodes.node_landing_temporal_workflow"
BUS_TICK_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_pr_landing_bus_tick_effect/bus_tick.overlay.example.yaml"
)
MERGE_1 = "act:merge:OmniNode-ai/omnimarket#1"
MERGE_3 = "act:merge:OmniNode-ai/omnimarket#3"


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    log = tmp_path / "steps.log"
    log.touch()
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv(
        "ONEX_LANDING_PASS_DECIDE_ARGV", json.dumps([PY, FAKE, "decide"])
    )
    monkeypatch.setenv("ONEX_LANDING_PASS_ACT_ARGV", json.dumps([PY, FAKE, "act"]))
    monkeypatch.setenv("ONEX_LANDING_PASS_STEP_STATE_DIR", str(tmp_path / "steps"))
    monkeypatch.setenv("ONEX_LANDING_PASS_ACT_STATE_DIR", str(tmp_path / "acts"))
    return {"log": log, "tmp": tmp_path}


def _steps(log: Path) -> Counter[str]:
    return Counter(
        line.split(":", 1)[0] + ":" + line.split(":", 1)[1].split("/", 1)[0]
        if line.split(":", 1)[0] in ("decide", "done-decide")
        else line
        for line in log.read_text(encoding="utf-8").splitlines()
        if line
    )


def _plan(*, act_enabled: bool) -> ModelLandingPassPlan:
    cfg = contract_config()
    cfg["act_enabled"] = act_enabled
    return build_plan(cfg)


def _worker(client: Client, queue: str) -> Worker:
    # A worker with no workflow cache holds no sticky queue, so a second worker picks the run up at once: the same
    # as a worker process that was killed and started again (its cache is gone with it).
    return Worker(
        client,
        task_queue=queue,
        workflows=[LandingPassWorkflow],
        activities=[LandingPassStepActivity(dict(os.environ)).landing_pass_step],
        max_cached_workflows=0,
    )


async def _result(handle: WorkflowHandle[Any, Any]) -> ModelLandingPassResult:
    return ModelLandingPassResult.model_validate_json(str(await handle.result()))


def _step_cmd(verb: str, step: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "-m", NODE, verb],
        input=json.dumps(step),
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ),
        timeout=120,
    )


# ---- one pass through the bus tick node --------------------------------------------------------------------------


async def test_landing_temporal_workflow_decides_through_the_decide_step(
    env: WorkflowEnvironment, files: dict[str, Path]
) -> None:
    async with _worker(env.client, "q"):
        started = await start_pass(
            env.client, _plan(act_enabled=False), workflow_id="pass", task_queue="q"
        )
        assert started.started
        result = await _result(env.client.get_workflow_handle("pass"))
    assert result.decision.status == "completed"
    assert [a.kind for a in result.decision.actions] == ["merge", "rerun", "merge"]
    assert result.act_enabled is False
    assert result.acted == ()
    steps = _steps(files["log"])
    assert steps["decide:pass"] == 1
    assert not any(k.startswith("act:") for k in steps)


async def test_landing_temporal_workflow_acts_once_per_declared_kind(
    env: WorkflowEnvironment, files: dict[str, Path]
) -> None:
    async with _worker(env.client, "q"):
        await start_pass(
            env.client, _plan(act_enabled=True), workflow_id="pass", task_queue="q"
        )
        result = await _result(env.client.get_workflow_handle("pass"))
    assert [(a.subject, a.outcome) for a in result.acted] == [
        ("OmniNode-ai/omnimarket#1", EnumLandingPassActOutcome.ACTED),
        ("OmniNode-ai/omnimarket#3", EnumLandingPassActOutcome.ACTED),
    ]
    steps = _steps(files["log"])
    assert steps[MERGE_1] == 1
    assert steps[MERGE_3] == 1
    assert "act:rerun:OmniNode-ai/omnimarket#2" not in steps


# ---- one pass at a time by workflow id ---------------------------------------------------------------------------


async def test_landing_temporal_workflow_one_pass_at_a_time(
    env: WorkflowEnvironment, files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    hang = files["tmp"] / "hang"
    hang.write_text("x")
    monkeypatch.setenv("FAKE_HANG", str(hang))
    monkeypatch.setenv("FAKE_HANG_ROLE", "decide")
    async with _worker(env.client, "q"):
        first = await start_pass(
            env.client, _plan(act_enabled=False), workflow_id="pass", task_queue="q"
        )
        for _ in range(300):
            if _steps(files["log"])["decide:pass"] == 1:
                break
            await asyncio.sleep(0.1)
        second = await start_pass(
            env.client, _plan(act_enabled=False), workflow_id="pass", task_queue="q"
        )
        assert first.started
        assert not second.started
        assert second.detail == PASS_RUNNING
        hang.unlink()
        await _result(env.client.get_workflow_handle("pass", run_id=first.run_id))
        # The pass is over: the next start under the same id starts the next pass.
        third = await start_pass(
            env.client, _plan(act_enabled=False), workflow_id="pass", task_queue="q"
        )
        assert third.started
        await _result(env.client.get_workflow_handle("pass", run_id=third.run_id))
    assert _steps(files["log"])["done-decide:pass"] == 2


# ---- a pass that dies is taken up by the next worker, with no merge done twice -----------------------------------


async def test_landing_temporal_workflow_dead_worker_pass_taken_up_no_merge_twice(
    env: WorkflowEnvironment, files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    hang = files["tmp"] / "hang"
    hang.write_text("x")
    monkeypatch.setenv("FAKE_HANG", str(hang))
    monkeypatch.setenv("FAKE_HANG_ROLE", "act")
    async with _worker(env.client, "q"):
        started = await start_pass(
            env.client, _plan(act_enabled=True), workflow_id="pass", task_queue="q"
        )
        for _ in range(300):
            if _steps(files["log"])[MERGE_1] == 1:
                break
            await asyncio.sleep(0.1)
        assert _steps(files["log"])[MERGE_1] == 1
    # The worker is gone, taking the merge command's process with it before it finished.
    hang.unlink()
    assert _steps(files["log"])["done-" + MERGE_1] == 0
    async with _worker(env.client, "q"):
        result = await _result(
            env.client.get_workflow_handle("pass", run_id=started.run_id)
        )
    steps = _steps(files["log"])
    assert steps[MERGE_1] == 1  # never started a second time
    assert steps[MERGE_3] == 1
    assert steps["decide:pass"] == 1
    assert [(a.subject, a.outcome) for a in result.acted] == [
        ("OmniNode-ai/omnimarket#1", EnumLandingPassActOutcome.UNKNOWN_AFTER_CRASH),
        ("OmniNode-ai/omnimarket#3", EnumLandingPassActOutcome.ACTED),
    ]


def test_landing_temporal_workflow_act_redelivery_runs_the_merge_once(
    files: dict[str, Path],
) -> None:
    step = {
        "step": "act",
        "step_key": "pass/r1/act/1",
        "workflow_id": "pass",
        "run_id": "r1",
        "action": {"kind": "merge", "subject": "OmniNode-ai/omnimarket#1"},
    }
    first = _step_cmd("act", step)
    again = _step_cmd("act", {**step, "step_key": "pass/r2/act/1", "run_id": "r2"})
    assert first.returncode == 0, first.stderr
    assert again.returncode == 0, again.stderr
    assert json.loads(first.stdout.splitlines()[-1])["outcome"] == "acted"
    assert json.loads(again.stdout.splitlines()[-1])["outcome"] == "already_acted"
    assert _steps(files["log"])[MERGE_1] == 1


def test_landing_temporal_workflow_act_refuses_while_no_act_command_is_declared(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_LANDING_PASS_ACT_ARGV")
    step = {
        "step": "act",
        "step_key": "pass/r1/act/1",
        "workflow_id": "pass",
        "run_id": "r1",
        "action": {"kind": "merge", "subject": "OmniNode-ai/omnimarket#1"},
    }
    proc = _step_cmd("act", step)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.splitlines()[-1])["outcome"] == "refused"
    assert _steps(files["log"])[MERGE_1] == 0
    assert not (files["tmp"] / "acts").exists()


def test_landing_temporal_workflow_decide_repeat_delivery_serves_one_tick(
    files: dict[str, Path],
) -> None:
    step = {
        "step": "decide",
        "step_key": "pass/r1/decide",
        "workflow_id": "pass",
        "run_id": "r1",
    }
    first = _step_cmd("decide", step)
    again = _step_cmd("decide", step)
    assert first.returncode == 0, first.stderr
    assert first.stdout == again.stdout
    assert _steps(files["log"])["decide:pass"] == 1


def test_landing_temporal_workflow_decide_serves_the_bus_tick_node(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No decide command named: the step serves one tick of the real bus tick node (its in-memory example overlay)."""
    monkeypatch.delenv("ONEX_LANDING_PASS_DECIDE_ARGV")
    monkeypatch.setenv("ONEX_LANDING_BUS_TICK_OVERLAY_FILE", str(BUS_TICK_EXAMPLE))
    monkeypatch.setenv("ONEX_HOST_NAME", "test-host")
    step = {
        "step": "decide",
        "step_key": "pass/r1/decide",
        "workflow_id": "pass",
        "run_id": "r1",
    }
    proc = _step_cmd("decide", step)
    assert proc.returncode == 0, proc.stderr
    answer = json.loads(proc.stdout.splitlines()[-1])
    # An empty in-memory bus holds no facts record: the tick took its lease and ended in its typed failed event.
    assert answer["status"] == "failed"
    assert answer["detail"]
    assert answer["actions"] == []
    assert answer["correlation_id"] == str(
        uuid.uuid5(uuid.NAMESPACE_URL, "landing-pass:pass/r1/decide")
    )


def test_landing_temporal_workflow_decide_refuses_without_a_host_name(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_LANDING_PASS_DECIDE_ARGV")
    monkeypatch.setenv("ONEX_LANDING_BUS_TICK_OVERLAY_FILE", str(BUS_TICK_EXAMPLE))
    monkeypatch.delenv("ONEX_HOST_NAME", raising=False)
    step = {
        "step": "decide",
        "step_key": "pass/r1/decide",
        "workflow_id": "pass",
        "run_id": "r1",
    }
    proc = _step_cmd("decide", step)
    assert json.loads(proc.stdout.splitlines()[-1])["status"] == "overlay_refused"


# ---- the act guard and the contract ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("intent", "done", "declared", "run", "outcome"),
    [
        (False, False, True, True, None),
        (True, False, True, False, EnumLandingPassActOutcome.UNKNOWN_AFTER_CRASH),
        (True, True, True, False, EnumLandingPassActOutcome.ALREADY_ACTED),
        (False, True, True, False, EnumLandingPassActOutcome.ALREADY_ACTED),
        (False, False, False, False, EnumLandingPassActOutcome.REFUSED),
        (True, False, False, False, EnumLandingPassActOutcome.UNKNOWN_AFTER_CRASH),
    ],
)
def test_landing_temporal_workflow_act_guard_cases(
    intent: bool,
    done: bool,
    declared: bool,
    run: bool,
    outcome: EnumLandingPassActOutcome | None,
) -> None:
    decision = HandlerLandingPassActGuard().handle(
        ModelLandingPassActGuardRequest(
            action_key="merge:OmniNode-ai/omnimarket#1",
            intent_recorded=intent,
            done_recorded=done,
            act_declared=declared,
        )
    )
    assert decision.run is run
    assert decision.outcome == outcome


def test_landing_temporal_workflow_contract_decides_only_and_names_node_commands() -> (
    None
):
    cfg = contract_config()
    assert cfg["act_enabled"] is False
    assert cfg["act_argv"] == []
    assert cfg["decide_argv"] == []
    for argv in cfg["steps"].values():
        assert argv[:3] == ["{python}", "-m", NODE]
    plan = build_plan(cfg)
    # the stored plan names no checkout: the worker that serves the step puts in its own interpreter (OMN-28211)
    assert plan.steps.decide[0] == "{python}"
    assert plan.act_kinds == ("merge",)
