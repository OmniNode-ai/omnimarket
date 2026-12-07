# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every scheduled or started Temporal run and every activity declares its bounds, so a stuck run ends and the next
tick runs. On h051 four runs were open for days (sprint closer, worktree prune, runner read, prove-running batch):
three were never polled by any worker and one kept timing out its workflow task, and no start declared an execution
timeout, so overlap policy Skip dropped every later tick.

Three kinds of proof: a source ratchet over every call that starts a run or an activity, the schedule each node builds
read back from Temporal's test server, and runs that really hang ending at their timeout on the time-skipping server.
"""

from __future__ import annotations

import ast
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    WorkflowFailureError,
)
from temporalio.exceptions import ActivityError, TimeoutError, TimeoutType
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.models.temporal_run_bounds import schedule_execution_timeout
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.models import ModelSprintCloserPlan
from omnimarket.nodes.node_worktree_prune_temporal_effect import (
    runtime_worktree_prune,
)
from omnimarket.nodes.node_worktree_prune_temporal_effect.handlers.temporal_worktree_prune import (
    WORKFLOW_NAME as PRUNE_WORKFLOW,
)
from omnimarket.nodes.node_worktree_prune_temporal_effect.handlers.temporal_worktree_prune import (
    WorktreePruneWorkflow,
    worktree_prune_step,
)
from omnimarket.nodes.node_worktree_prune_temporal_effect.models import (
    ModelPruneHostTarget,
    ModelWorktreePrunePlan,
    ModelWorktreePruneRunResult,
)

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[1] / "src" / "omnimarket"
QUEUE = "run-bounds-test"

ACTIVITY_CALLS = {"execute_activity", "execute_local_activity"}
CHILD_CALLS = {"execute_child_workflow", "start_child_workflow"}
START_CALLS = {"start_workflow", "execute_workflow", "ScheduleActionStartWorkflow"}


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def unbounded_calls(source: str) -> list[str]:
    """Each call that starts a run or an activity without the bounds that end it, as ``name:line missing``."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        kws = {k.arg for k in node.keywords if k.arg}
        if name in ACTIVITY_CALLS:
            if not kws & {"start_to_close_timeout", "schedule_to_close_timeout"}:
                found.append(f"{name}:{node.lineno} start_to_close_timeout")
            if not kws & {"schedule_to_start_timeout", "schedule_to_close_timeout"}:
                found.append(f"{name}:{node.lineno} schedule_to_start_timeout")
        elif name in CHILD_CALLS | START_CALLS and not kws & {
            "execution_timeout",
            "run_timeout",
        }:
            found.append(f"{name}:{node.lineno} execution_timeout")
    return found


def test_ratchet_flags_unbounded_calls_positive_control() -> None:
    bad = (
        "async def f(client):\n"
        "    await workflow.execute_activity('a', args=[])\n"
        "    await workflow.execute_child_workflow('w', id='x')\n"
        "    await client.start_workflow('w', id='x', task_queue='q')\n"
        "    ScheduleActionStartWorkflow('w', id='x', task_queue='q')\n"
    )
    assert len(unbounded_calls(bad)) == 5
    good = (
        "async def f(client):\n"
        "    await workflow.execute_activity('a', start_to_close_timeout=1, schedule_to_start_timeout=2)\n"
        "    await client.start_workflow('w', execution_timeout=3)\n"
    )
    assert unbounded_calls(good) == []


def test_every_scheduled_run_and_activity_declares_its_bounds() -> None:
    offenders: list[str] = []
    scanned = 0
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text()
        if not any(w in text for w in (*ACTIVITY_CALLS, *CHILD_CALLS, *START_CALLS)):
            continue
        scanned += 1
        offenders += [f"{path.relative_to(SRC)} {o}" for o in unbounded_calls(text)]
    assert scanned >= 4  # the two workflow handlers and the two runtimes at least
    assert offenders == []


def test_schedule_execution_timeout_ends_the_run_before_the_next_tick() -> None:
    assert schedule_execution_timeout(timedelta(hours=2)) == timedelta(minutes=108)
    for every in (timedelta(hours=1), timedelta(hours=6), timedelta(minutes=5)):
        assert timedelta(0) < schedule_execution_timeout(every) < every
    with pytest.raises(ValueError, match="positive"):
        schedule_execution_timeout(timedelta(0))


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


class _RecordingClient:
    """The test server has no schedule service: this client keeps the schedule the node builds, as given to Temporal."""

    def __init__(self) -> None:
        self.schedules: dict[str, Schedule] = {}

    async def create_schedule(self, schedule_id: str, schedule: Schedule) -> None:
        self.schedules[schedule_id] = schedule

    def action(self, schedule_id: str) -> ScheduleActionStartWorkflow:
        action = self.schedules[schedule_id].action
        assert isinstance(action, ScheduleActionStartWorkflow)
        return action


async def test_sprint_closer_schedule_carries_an_execution_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _RecordingClient()

    async def _client(target: str, namespace: str) -> _RecordingClient:
        return fake

    monkeypatch.setattr(runtime_sprint_closer, "_client", _client)
    plan = ModelSprintCloserPlan.model_validate(
        {
            "trigger": "schedule",
            "project_id": "p",
            "owner_assignees": ["o"],
            "actor": "a",
        }
    )
    await runtime_sprint_closer.create_schedule("t", "default", QUEUE, plan, "sc", 2)
    assert fake.action("sc").execution_timeout == timedelta(minutes=108)


async def test_worktree_prune_schedule_carries_an_execution_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _RecordingClient()

    async def _client(target: str, namespace: str) -> _RecordingClient:
        return fake

    monkeypatch.setattr(runtime_worktree_prune, "_client", _client)
    await runtime_worktree_prune.create_schedule(
        "t", "default", QUEUE, _plan([_host(("true",))]), "wp", timedelta(hours=6), None
    )
    assert fake.action("wp").execution_timeout == timedelta(hours=5, minutes=24)


def _host(argv: tuple[str, ...]) -> ModelPruneHostTarget:
    return ModelPruneHostTarget(
        host="h-stuck",
        task_queue=QUEUE,
        pruner_argv=argv,
        disk_path="/",
        disk_bar_percent=100.0,
    )


def _plan(hosts: list[ModelPruneHostTarget], **kw: object) -> ModelWorktreePrunePlan:
    base: dict[str, object] = {
        "trigger": "manual",
        "hosts": hosts,
        "retry_initial_seconds": 1,
        "max_attempts": 1,
        "report_argv": (
            sys.executable,
            "-m",
            "omnimarket.nodes.node_worktree_prune_temporal_effect",
            "report",
        ),
    }
    base.update(kw)
    return ModelWorktreePrunePlan.model_validate(base)


async def test_stuck_activity_ends_at_its_timeout_and_the_run_goes_on(
    env: WorkflowEnvironment,
) -> None:
    """A pruner that never returns is ended by start-to-close; the host gets a failed row and the run completes."""
    hang = (sys.executable, "-c", "import time; time.sleep(3600)")
    plan = _plan([_host(hang)], activity_timeout_seconds=5)
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[WorktreePruneWorkflow],
        activities=[worktree_prune_step],
    ):
        raw = await env.client.execute_workflow(
            PRUNE_WORKFLOW,
            plan.model_dump_json(),
            id=f"prune-stuck-{uuid.uuid4()}",
            task_queue=QUEUE,
            execution_timeout=timedelta(minutes=30),
        )
    result = ModelWorktreePruneRunResult.model_validate_json(raw)
    assert [r.status for r in result.rows] != ["ok"]
    assert "timeout" in (result.rows[0].error or "").lower()


async def test_run_no_worker_polls_ends_at_its_execution_timeout(
    env: WorkflowEnvironment,
) -> None:
    """The h051 case: the queue's worker does not carry the node, the workflow task is never taken. The run ends."""
    handle = await env.client.start_workflow(
        PRUNE_WORKFLOW,
        _plan([_host(("true",))]).model_dump_json(),
        id=f"prune-unpolled-{uuid.uuid4()}",
        task_queue="queue-nobody-polls",
        execution_timeout=timedelta(seconds=3),
    )
    with pytest.raises(WorkflowFailureError) as err:
        await handle.result()
    assert isinstance(err.value.cause, TimeoutError)
    assert err.value.cause.type == TimeoutType.START_TO_CLOSE
    desc = await handle.describe()
    assert desc.status is not None
    assert desc.status.name == "TIMED_OUT"


async def test_activity_no_worker_polls_ends_at_schedule_to_start(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host whose activity queue has no worker fails at schedule-to-start instead of waiting for ever."""
    # the workflow module reads the bound when the worker loads it; a short one keeps the test in real seconds
    monkeypatch.setattr(
        "omnimarket.models.temporal_run_bounds.ACTIVITY_SCHEDULE_TO_START",
        timedelta(seconds=3),
    )
    host = ModelPruneHostTarget(
        host="h-nobody",
        task_queue="activity-queue-nobody-polls",
        pruner_argv=("true",),
        disk_path="/",
        disk_bar_percent=100.0,
    )
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[WorktreePruneWorkflow],
        activities=[worktree_prune_step],
    ):
        with pytest.raises(WorkflowFailureError) as err:
            await env.client.execute_workflow(
                PRUNE_WORKFLOW,
                _plan([host]).model_dump_json(),
                id=f"prune-act-{uuid.uuid4()}",
                task_queue=QUEUE,
                execution_timeout=timedelta(minutes=5),
            )
    cause = err.value.cause
    assert isinstance(cause, ActivityError)
    assert isinstance(cause.cause, TimeoutError)
    assert cause.cause.type == TimeoutType.SCHEDULE_TO_START
