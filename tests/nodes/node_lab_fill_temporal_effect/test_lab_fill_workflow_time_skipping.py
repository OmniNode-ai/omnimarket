# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26962 AC1: the lab fill runs as a Temporal workflow whose plan and launch steps are activities, on a schedule that
declares an execution timeout and a schedule-to-start timeout. Proven on Temporal's time-skipping test server."""

from __future__ import annotations

import json
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    WorkflowFailureError,
)
from temporalio.exceptions import ActivityError, TimeoutError, TimeoutType
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lab_fill_temporal
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.temporal_lab_fill import (
    LAB_FILL_STEP,
    WORKFLOW_NAME,
    LabFillWorkflow,
    lab_fill_step,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
    ModelLabFillRunResult,
    ModelLabFillTemporalPlan,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    ACTIVITY_SCHEDULE_TO_START,
)

pytestmark = pytest.mark.unit

QUEUE = "lab-fill-test"


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


def _plan(**kw: object) -> ModelLabFillTemporalPlan:
    base: dict[str, object] = {
        "task_queue": QUEUE,
        "plan_argv": (
            sys.executable,
            "-c",
            "print('noise'); print('{\"fire_id\": \"f1\"}')",
        ),
        # the launch step reads the plan step's answer on stdin and echoes it with a marker
        "launch_argv": (
            sys.executable,
            "-c",
            "import sys; print('launched ' + sys.stdin.read().strip())",
        ),
        "max_attempts": 1,
        "retry_initial_seconds": 1,
    }
    base.update(kw)
    return ModelLabFillTemporalPlan.model_validate(base)


class _RecordingClient:
    """The test server has no schedule service: this client keeps the schedule the node builds, as given to Temporal."""

    def __init__(self) -> None:
        self.schedules: dict[str, Schedule] = {}

    async def create_schedule(self, schedule_id: str, schedule: Schedule) -> None:
        self.schedules[schedule_id] = schedule


async def test_one_scheduled_fill_runs_plan_then_launch_inside_its_timeout(
    env: WorkflowEnvironment,
) -> None:
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[LabFillWorkflow],
        activities=[lab_fill_step],
    ):
        handle = await env.client.start_workflow(
            WORKFLOW_NAME,
            _plan().model_dump_json(),
            id=f"lab-fill-{uuid.uuid4()}",
            task_queue=QUEUE,
            execution_timeout=timedelta(minutes=18),
        )
        raw = await handle.result()
    result = ModelLabFillRunResult.model_validate_json(raw)
    assert result.plan_output == '{"fire_id": "f1"}'
    assert result.launch_output == 'launched {"fire_id": "f1"}'
    desc = await handle.describe()
    assert desc.status is not None
    assert desc.status.name == "COMPLETED"
    history = await handle.fetch_history()
    scheduled = [
        e.activity_task_scheduled_event_attributes
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
    ]
    assert [a.activity_type.name for a in scheduled] == [LAB_FILL_STEP, LAB_FILL_STEP]
    for attrs in scheduled:
        assert (
            attrs.schedule_to_start_timeout.ToTimedelta() == ACTIVITY_SCHEDULE_TO_START
        )
        assert attrs.start_to_close_timeout.ToTimedelta() > timedelta(0)


async def test_both_steps_run_with_the_plan_s_step_environment(
    env: WorkflowEnvironment,
) -> None:
    """The worker unit sets no OMNIBASE_PATH (the closer's drift guard needs it unset), so the plan carries the
    environment its two steps need and the activity adds it to the step's process."""
    show = "import os; print('pool=' + os.environ['LAB_FILL_POOL_ROOT'])"
    plan = _plan(
        plan_argv=(sys.executable, "-c", show),
        launch_argv=(sys.executable, "-c", show),
        step_env={"LAB_FILL_POOL_ROOT": "/pool"},
    )
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[LabFillWorkflow],
        activities=[lab_fill_step],
    ):
        raw = await env.client.execute_workflow(
            WORKFLOW_NAME,
            plan.model_dump_json(),
            id=f"lab-fill-env-{uuid.uuid4()}",
            task_queue=QUEUE,
            execution_timeout=timedelta(minutes=18),
        )
    result = ModelLabFillRunResult.model_validate_json(raw)
    assert result.plan_output == "pool=/pool"
    assert result.launch_output == "pool=/pool"


async def test_a_failed_plan_step_does_not_launch(env: WorkflowEnvironment) -> None:
    plan = _plan(plan_argv=(sys.executable, "-c", "raise SystemExit(3)"))
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[LabFillWorkflow],
        activities=[lab_fill_step],
    ):
        with pytest.raises(WorkflowFailureError) as err:
            await env.client.execute_workflow(
                WORKFLOW_NAME,
                plan.model_dump_json(),
                id=f"lab-fill-bad-{uuid.uuid4()}",
                task_queue=QUEUE,
                execution_timeout=timedelta(minutes=18),
            )
    assert isinstance(err.value.cause, ActivityError)


async def test_activity_no_worker_polls_ends_at_schedule_to_start(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds.ACTIVITY_SCHEDULE_TO_START",
        timedelta(seconds=3),
    )
    plan = _plan(task_queue="activity-queue-nobody-polls")
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[LabFillWorkflow],
        activities=[lab_fill_step],
    ):
        with pytest.raises(WorkflowFailureError) as err:
            await env.client.execute_workflow(
                WORKFLOW_NAME,
                plan.model_dump_json(),
                id=f"lab-fill-nopoll-{uuid.uuid4()}",
                task_queue=QUEUE,
                execution_timeout=timedelta(minutes=5),
            )
    cause = err.value.cause
    assert isinstance(cause, ActivityError)
    assert isinstance(cause.cause, TimeoutError)
    assert cause.cause.type == TimeoutType.SCHEDULE_TO_START


async def test_schedule_declares_an_execution_timeout_shorter_than_its_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _RecordingClient()

    async def _client(target: str, namespace: str) -> _RecordingClient:
        return fake

    monkeypatch.setattr(runtime_lab_fill_temporal, "_client", _client)
    await runtime_lab_fill_temporal.create_schedule(
        "t", "default", QUEUE, _plan(), "lab-fill-test", timedelta(minutes=20)
    )
    action = fake.schedules["lab-fill-test"].action
    assert isinstance(action, ScheduleActionStartWorkflow)
    assert action.execution_timeout == timedelta(minutes=18)
    assert action.task_queue == QUEUE
    assert json.loads(
        action.args[0] if isinstance(action.args[0], str) else "{}"
    )  # the plan rides as JSON


def test_the_scheduled_plan_carries_the_lab_fill_tick_environment() -> None:
    plan = runtime_lab_fill_temporal.build_plan(
        runtime_lab_fill_temporal.load_config(),
        task_queue=QUEUE,
        python=sys.executable,
        registry_root="/omni",
        overlay_roots="/ov",
    )
    assert plan.step_env["OMNIBASE_PATH"] == "/omni"
    assert plan.step_env["ONEX_STATE_DIR"] == "/omni/.onex_state"
    assert plan.step_env["PATH"].startswith("/omni/omnibase_infra/scripts:")


_ABSENT_PLAN = (
    "import sys; "
    "sys.stderr.write('MISSING integration-ledger age=absent bound=7200\\n"
    "lab-fill unit: step=tick REFUSED reason=work-source:integration-ledger detail=FileNotFoundError\\n'); "
    "raise SystemExit(69)"
)
_STALE_PLAN = (
    "import sys; "
    "sys.stderr.write('MISSING pool-snapshot age=218 bound=180\\n'); "
    "raise SystemExit(69)"
)


async def test_a_plan_whose_declared_source_is_absent_skips_the_run_by_name(
    env: WorkflowEnvironment,
) -> None:
    """The integration ledger lives on the Mac, so on h051 the plan refuses with age=absent. That is not a failure the
    retry can clear: the run completes, names the source, and launches nothing."""
    marker = "import sys; print('launched')"
    plan = _plan(
        plan_argv=(sys.executable, "-c", _ABSENT_PLAN),
        launch_argv=(sys.executable, "-c", marker),
        max_attempts=3,
    )
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[LabFillWorkflow],
        activities=[lab_fill_step],
    ):
        handle = await env.client.start_workflow(
            WORKFLOW_NAME,
            plan.model_dump_json(),
            id=f"lab-fill-absent-{uuid.uuid4()}",
            task_queue=QUEUE,
            execution_timeout=timedelta(minutes=18),
        )
        raw = await handle.result()
    result = ModelLabFillRunResult.model_validate_json(raw)
    assert result.plan_output == "SKIPPED source=integration-ledger"
    assert result.launch_output == ""
    history = await handle.fetch_history()
    scheduled = [
        e
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
    ]
    assert len(scheduled) == 1  # no launch activity
    started = [
        e
        for e in history.events
        if e.HasField("activity_task_started_event_attributes")
    ]
    assert len(started) == 1  # and no retry of the plan


async def test_a_stale_input_still_fails_the_plan_attempt(
    env: WorkflowEnvironment,
) -> None:
    plan = _plan(plan_argv=(sys.executable, "-c", _STALE_PLAN))
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[LabFillWorkflow],
        activities=[lab_fill_step],
    ):
        with pytest.raises(WorkflowFailureError):
            await env.client.execute_workflow(
                WORKFLOW_NAME,
                plan.model_dump_json(),
                id=f"lab-fill-stale-{uuid.uuid4()}",
                task_queue=QUEUE,
                execution_timeout=timedelta(minutes=18),
            )
