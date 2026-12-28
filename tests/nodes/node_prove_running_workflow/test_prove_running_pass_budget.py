# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly pass ends inside its period and writes the alarm row when it cannot finish.

The 03:00Z hourly pass of 2026-12-20 (fixture ``hourly_run_2026-12-20T0300Z_history.json``, the run's own event list read
from the Temporal server, with nothing in it to scrub) scheduled its first step, ``read_not_running``, at 03:00:00 and
heard nothing from it for 54 minutes: the step resolves about 1500 merge shas at about 11 s each, so attempt 1 ran its
1800 s start-to-close timeout, attempt 2 was still heartbeating at 03:53:31, and the workflow's execution timeout of 3240 s
closed the run TIMED_OUT with no row written. Three attempts of 1800 s cannot fit a 3240 s run. The tests below run the
workflow with the recorded timeouts on the time-skipping server.

The test server's clock runs at wall speed while a step's process runs, so a server limit over the closing write judges how
fast the runner starts an interpreter. ``_ClosingWriteOffTheServerClock`` gives the pass its execution timeout to plan by,
leaves the server without one and takes the start-to-close limit off the closing write. What the server limit showed is
read from the run's history instead: the closing write was asked for before the execution timeout was up. The
``slow_closing_process`` tests plant the slow start on the server's clock, one second longer than the reserve.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from temporalio import workflow
from temporalio.client import WorkflowExecutionStatus, WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
    StartActivityInput,
    UnsandboxedWorkflowRunner,
    Worker,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
    WorkflowOutboundInterceptor,
)

from omnimarket.models.temporal_run_bounds import schedule_execution_timeout
from omnimarket.nodes.node_prove_running_workflow import (
    runtime_prove_running as runtime,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running import (
    WORKFLOW_NAME,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running_batch import (
    BATCH_ACTIVITY_NAME,
    BATCH_WORKFLOW_NAME,
    ProveRunningBatchWorkflow,
    prove_running_batch_step,
    prove_running_earlier,
)
from omnimarket.nodes.node_prove_running_workflow.models import (
    ModelProveRunningBatchResult,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_batch import (
    _worker,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_batch import (
    batch_files as batch_files,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_workflow import (
    FAKE,
    QUEUE,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_workflow import (
    env as env,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_workflow import (
    files as files,
)

pytestmark = pytest.mark.unit

HISTORY = json.loads(
    (
        Path(__file__).parent / "fixtures" / "hourly_run_2026-12-20T0300Z_history.json"
    ).read_text(encoding="utf-8")
)
# A hung step is a real process, so the recorded timeouts run at one hundredth of their size: the ratios the run died of
# (three attempts of a step timeout against one execution timeout) are the recorded ones.
SCALE = 100
HANG = [sys.executable, "-c", "import time; time.sleep(120)"]
CLOSING_STEP = "write_line_result"
NO_SERVER_LIMIT = timedelta(days=365)


def _recorded() -> dict[str, int]:
    started, scheduled, closed = (
        next(e for e in HISTORY["events"] if e["type"] == kind)
        for kind in (
            "WORKFLOW_EXECUTION_STARTED",
            "ACTIVITY_TASK_SCHEDULED",
            "WORKFLOW_EXECUTION_TIMED_OUT",
        )
    )

    def _at(event: dict[str, str]) -> datetime:
        return datetime.fromisoformat(event["time"].replace("Z", "+00:00"))

    return {
        "execution_timeout": started["execution_timeout_seconds"],
        "step_timeout": scheduled["start_to_close_seconds"],
        "step_attempts": scheduled["maximum_attempts"],
        "ran_seconds": int((_at(closed) - _at(started)).total_seconds()),
    }


def test_recorded_run_is_the_step_timeouts_outlasting_the_run() -> None:
    """The recorded numbers: the run's whole life was one step whose retries could not fit the run."""
    recorded = _recorded()
    assert [e["type"] for e in HISTORY["events"]][-2:] == [
        "ACTIVITY_TASK_SCHEDULED",
        "WORKFLOW_EXECUTION_TIMED_OUT",
    ]
    assert recorded["ran_seconds"] == recorded["execution_timeout"] == 3240
    assert (
        recorded["execution_timeout"]
        == schedule_execution_timeout(timedelta(hours=1)).total_seconds()
    )
    assert recorded["step_timeout"] * recorded["step_attempts"] == 5400
    (pending,) = HISTORY["pending_activities_at_close"]
    assert (pending["attempt"], pending["last_failure"]) == (
        2,
        "activity StartToClose timeout",
    )


def _is_closing_write(args: Any) -> bool:
    return len(args) == 2 and json.loads(args[1])["step"] == CLOSING_STEP


class _ClosingWriteOffTheServerClock(Interceptor):
    """No server limit bears on how long the closing write's process takes; the pass still plans by ``declared``.

    ``slow_start_seconds`` is the planted fault: that much server time passes before the closing write's process starts.
    """

    def __init__(
        self,
        env: WorkflowEnvironment,
        declared: timedelta,
        slow_start_seconds: int,
    ) -> None:
        self._env = env
        self._declared = declared
        self._slow_start_seconds = slow_start_seconds

    def intercept_activity(
        self, next: ActivityInboundInterceptor
    ) -> ActivityInboundInterceptor:
        env, seconds = self._env, self._slow_start_seconds

        class _SlowStart(ActivityInboundInterceptor):
            async def execute_activity(self, input: ExecuteActivityInput) -> Any:
                if seconds and _is_closing_write(input.args):
                    await env.sleep(seconds)
                return await super().execute_activity(input)

        return _SlowStart(next)

    def workflow_interceptor_class(
        self, input: WorkflowInterceptorClassInput
    ) -> type[WorkflowInboundInterceptor]:
        declared = self._declared

        class _Outbound(WorkflowOutboundInterceptor):
            def info(self) -> workflow.Info:
                info = super().info()
                if info.workflow_type != BATCH_WORKFLOW_NAME:
                    return info
                return dataclasses.replace(info, execution_timeout=declared)

            def start_activity(
                self, input: StartActivityInput
            ) -> workflow.ActivityHandle[Any]:
                if input.activity == BATCH_ACTIVITY_NAME and _is_closing_write(
                    input.args
                ):
                    input = dataclasses.replace(
                        input, start_to_close_timeout=NO_SERVER_LIMIT
                    )
                return super().start_activity(input)

        class _Inbound(WorkflowInboundInterceptor):
            def init(self, outbound: WorkflowOutboundInterceptor) -> None:
                super().init(_Outbound(outbound))

        return _Inbound


async def _closing_write_asked_after(
    handle: WorkflowHandle[object, str],
) -> timedelta:
    """Server time from the run's start to the step that writes its closing row."""
    events = (await handle.fetch_history()).events
    (scheduled,) = (
        event
        for event in events
        if event.HasField("activity_task_scheduled_event_attributes")
        and event.activity_task_scheduled_event_attributes.activity_type.name
        == BATCH_ACTIVITY_NAME
        and CLOSING_STEP.encode()
        in event.activity_task_scheduled_event_attributes.input.payloads[1].data
    )
    return scheduled.event_time.ToDatetime() - events[0].event_time.ToDatetime()


async def _run_pass(
    env: WorkflowEnvironment,
    batch_id: str,
    steps: dict[str, list[str]],
    *,
    execution_timeout: int,
    step_timeout: int,
    step_attempts: int,
    reserve_divisor: int,
    closing_write_slow_start: int = 0,
) -> tuple[ModelProveRunningBatchResult, WorkflowExecutionStatus | None]:
    cfg = runtime.contract_config()
    cfg["batch"]["steps"].update(steps)
    cfg["batch"]["step_timeout_seconds"] = step_timeout
    cfg["batch"]["step_max_attempts"] = step_attempts
    cfg["batch"]["pass_reserve_divisor"] = reserve_divisor
    declared = timedelta(seconds=execution_timeout)
    clock = _ClosingWriteOffTheServerClock(env, declared, closing_write_slow_start)
    async with _worker(env.client, interceptors=[clock]):
        handle = await env.client.start_workflow(
            ProveRunningBatchWorkflow.run,
            runtime.build_batch_plan(cfg).model_dump_json(),
            id=batch_id,
            task_queue=QUEUE,
        )
        result = ModelProveRunningBatchResult.model_validate_json(await handle.result())
        assert await _closing_write_asked_after(handle) < declared
        return result, (await handle.describe()).status


def _batch_steps(**overrides: list[str]) -> dict[str, list[str]]:
    steps = {
        name: [sys.executable, FAKE, "batch-step", verb]
        for name, verb in (
            ("read_not_running", "read-not-running"),
            ("group_by_host", "group-by-host"),
            ("write_line_result", "write-line-row"),
        )
    }
    return {**steps, **overrides}


def _read_hang_execution_timeout() -> int:
    return _recorded()["execution_timeout"] * 3 // 2 // SCALE


async def _hung_read_ends_with_an_alarm_row(
    env: WorkflowEnvironment,
    batch_files: dict[str, Path],
    *,
    closing_write_slow_start: int = 0,
) -> None:
    recorded = _recorded()
    result, status = await _run_pass(
        env,
        "batch-read-hangs",
        _batch_steps(read_not_running=HANG),
        execution_timeout=_read_hang_execution_timeout(),
        step_timeout=recorded["step_timeout"] // SCALE,
        step_attempts=recorded["step_attempts"],
        reserve_divisor=3,
        closing_write_slow_start=closing_write_slow_start,
    )
    assert status is WorkflowExecutionStatus.COMPLETED
    assert result.read_changes == 0
    (kind,) = result.results.values()
    assert kind in ("blocked", "next-step")
    rows = batch_files["ledger"].read_text(encoding="utf-8").splitlines()
    (row,) = rows
    assert " | STATUS | lane=prove-running | ticket=OMN-24901 | " in row
    assert "case=pass-budget-spent" in row
    assert "batch=batch-read-hangs" in row
    assert "read_not_running" in row


async def test_recorded_read_step_that_never_returns_ends_the_run_with_an_alarm_row(
    env: WorkflowEnvironment, batch_files: dict[str, Path]
) -> None:
    """The first step never answers: the run ends before its execution timeout, COMPLETED, with one alarm row.

    The run is one and a half times the recorded one and keeps a third of it for the closing write. The step's attempts
    still outlast the run."""
    await _hung_read_ends_with_an_alarm_row(env, batch_files)


async def test_slow_closing_process_after_a_hung_read_still_writes_the_alarm_row(
    env: WorkflowEnvironment, batch_files: dict[str, Path]
) -> None:
    reserve = _read_hang_execution_timeout() // 3
    await _hung_read_ends_with_an_alarm_row(
        env, batch_files, closing_write_slow_start=reserve + 1
    )


async def _open_changes_end_in_one_summary_row(
    env: WorkflowEnvironment,
    batch_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    *,
    closing_write_slow_start: int = 0,
) -> None:
    monkeypatch.setenv("FAKE_RUNNING_AFTER", "0")
    result, status = await _run_pass(
        env,
        "batch-children-open",
        _batch_steps(),
        execution_timeout=600,
        step_timeout=300,
        step_attempts=1,
        reserve_divisor=2,
        closing_write_slow_start=closing_write_slow_start,
    )
    assert status is WorkflowExecutionStatus.COMPLETED
    assert result.read_changes == 3
    assert result.results_written == 0
    assert result.summary is not None
    assert result.summary.budget_spent == 3
    (row,) = batch_files["ledger"].read_text(encoding="utf-8").splitlines()
    assert " | case=pass-summary | " in row
    assert " | budget_spent=3 | " in row
    assert " | stopped_in=children | " in row


async def test_changes_still_open_when_the_budget_is_spent_end_in_one_row_each(
    env: WorkflowEnvironment,
    batch_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every change is started, none finishes inside the pass (each reads for 360 s, the pass has 300 s): the summary
    row counts them."""
    await _open_changes_end_in_one_summary_row(env, batch_files, monkeypatch)


async def test_slow_closing_process_with_changes_still_open_still_writes_the_summary_row(
    env: WorkflowEnvironment,
    batch_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _open_changes_end_in_one_summary_row(
        env, batch_files, monkeypatch, closing_write_slow_start=600 // 2 + 1
    )


@workflow.defn(name=WORKFLOW_NAME)
class _SlowToCancelProof:
    """A proof that outlasts the run, both before and after it is asked to cancel."""

    @workflow.run
    async def run(self, plan_json: str) -> str:
        try:
            await workflow.sleep(3600)
        except asyncio.CancelledError:
            await workflow.sleep(3600)
            raise
        return plan_json


async def test_closing_row_does_not_wait_for_a_proof_to_confirm_its_cancel(
    env: WorkflowEnvironment, batch_files: dict[str, Path]
) -> None:
    """The budget cancels every open proof; one that is slow to confirm must not use up the reserve for the row."""
    cfg = runtime.contract_config()
    cfg["batch"]["steps"].update(_batch_steps())
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[ProveRunningBatchWorkflow, _SlowToCancelProof],
        activities=[prove_running_batch_step, prove_running_earlier],
        # The stand-in proof lives in this module, which the workflow sandbox cannot import.
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        handle = await env.client.start_workflow(
            ProveRunningBatchWorkflow.run,
            runtime.build_batch_plan(cfg).model_dump_json(),
            id="batch-slow-cancel",
            task_queue=QUEUE,
            execution_timeout=timedelta(seconds=3240),
        )
        result = ModelProveRunningBatchResult.model_validate_json(await handle.result())
    assert result.summary is not None
    assert result.summary.budget_spent == 3
    (row,) = batch_files["ledger"].read_text(encoding="utf-8").splitlines()
    assert " | stopped_in=children | " in row
