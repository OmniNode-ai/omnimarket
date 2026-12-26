# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly pass ends inside its period and writes the alarm row when it cannot finish.

The 03:00Z hourly pass of 2026-12-20 (fixture ``hourly_run_2026-12-20T0300Z_history.json``, the run's own event list read
from the Temporal server, with nothing in it to scrub) scheduled its first step, ``read_not_running``, at 03:00:00 and
heard nothing from it for 54 minutes: the step resolves about 1500 merge shas at about 11 s each, so attempt 1 ran its
1800 s start-to-close timeout, attempt 2 was still heartbeating at 03:53:31, and the workflow's execution timeout of 3240 s
closed the run TIMED_OUT with no row written. Three attempts of 1800 s cannot fit a 3240 s run. The tests below run the
workflow with the recorded timeouts on the time-skipping server.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from temporalio import workflow
from temporalio.client import WorkflowExecutionStatus
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from omnimarket.models.temporal_run_bounds import schedule_execution_timeout
from omnimarket.nodes.node_prove_running_workflow import (
    runtime_prove_running as runtime,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running import (
    WORKFLOW_NAME,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running_batch import (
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


async def _run_pass(
    env: WorkflowEnvironment,
    batch_id: str,
    steps: dict[str, list[str]],
    *,
    execution_timeout: int,
    step_timeout: int,
    step_attempts: int,
    reserve_divisor: int | None = None,
) -> tuple[ModelProveRunningBatchResult, WorkflowExecutionStatus | None]:
    cfg = runtime.contract_config()
    cfg["batch"]["steps"].update(steps)
    cfg["batch"]["step_timeout_seconds"] = step_timeout
    cfg["batch"]["step_max_attempts"] = step_attempts
    if reserve_divisor is not None:
        cfg["batch"]["pass_reserve_divisor"] = reserve_divisor
    async with _worker(env.client):
        handle = await env.client.start_workflow(
            ProveRunningBatchWorkflow.run,
            runtime.build_batch_plan(cfg).model_dump_json(),
            id=batch_id,
            task_queue=QUEUE,
            execution_timeout=timedelta(seconds=execution_timeout),
        )
        result = ModelProveRunningBatchResult.model_validate_json(await handle.result())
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


async def test_recorded_read_step_that_never_returns_ends_the_run_with_an_alarm_row(
    env: WorkflowEnvironment, batch_files: dict[str, Path]
) -> None:
    """The first step never answers: the run ends before its execution timeout, COMPLETED, with one alarm row.

    The run is one and a half times the recorded one and keeps a third of it for the closing write, a real process: the
    recorded tenth is 3 s here, which ran out on a loaded runner. The step's attempts still outlast the run."""
    recorded = _recorded()
    result, status = await _run_pass(
        env,
        "batch-read-hangs",
        _batch_steps(read_not_running=HANG),
        execution_timeout=recorded["execution_timeout"] * 3 // 2 // SCALE,
        step_timeout=recorded["step_timeout"] // SCALE,
        step_attempts=recorded["step_attempts"],
        reserve_divisor=3,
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


async def test_changes_still_open_when_the_budget_is_spent_end_in_one_row_each(
    env: WorkflowEnvironment,
    batch_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every change is started, none finishes inside the pass (each reads for 360 s, the pass has 300 s): the summary
    row counts them.

    The closing write is a real process and the server's clock runs while it does, so the pass keeps 300 s of its
    600 s for it: a 20 s reserve ran out on a loaded runner and the run ended TIMED_OUT."""
    monkeypatch.setenv("FAKE_RUNNING_AFTER", "0")
    result, status = await _run_pass(
        env,
        "batch-children-open",
        _batch_steps(),
        execution_timeout=600,
        step_timeout=300,
        step_attempts=1,
        reserve_divisor=2,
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
