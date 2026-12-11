# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill as a Temporal workflow: one plan step, then one launch step, each an activity running a node command.

The plan step is the lab-fill tick's plan mode (it reads the pool, selects, and prints the tick request); the launch
step is the tick entry, which reads that request on stdin and launches the lanes. The workflow body orders the two and
decides nothing else. Every activity declares a schedule-to-start timeout (no worker polling the queue fails it, it is
not retried) and a start-to-close timeout; the schedule starts each run with an execution timeout.
"""

from __future__ import annotations

import re
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.step_runner import (
        run_step_process,
    )
    from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
        ModelLabFillRunResult,
        ModelLabFillTemporalPlan,
        lab_fill_bounds,
    )

WORKFLOW_NAME = "LabFillWorkflow"
LAB_FILL_STEP = "lab_fill_step"
# The tick's exit for an input that was unavailable, and the line it writes first naming the source (``age=absent`` when
# nothing exists to age: the declared file is not on this host). An absent source no retry can bring back, so the step ends
# as a named skip; a stale one (an age) still fails the attempt and is retried.
EXIT_INPUT_UNAVAILABLE = 69
SKIPPED_PREFIX = "SKIPPED source="
_ABSENT_SOURCE = re.compile(r"^MISSING (\S+) age=absent\b", re.MULTILINE)


@activity.defn(name=LAB_FILL_STEP)
async def lab_fill_step(
    argv: list[str], step_key: str, stdin: str, env: dict[str, str] | None = None
) -> str:
    """Run one step's node command; its last output line is the answer. A non-zero exit fails the attempt."""
    result = await run_step_process(
        tuple(argv),
        stdin,
        step_key=step_key,
        attempt=activity.info().attempt,
        heartbeat=lambda: activity.heartbeat(step_key),
        extra_env=env,
    )
    if result.exit_code == EXIT_INPUT_UNAVAILABLE:
        absent = _ABSENT_SOURCE.search(result.error)
        if absent is not None:
            return f"{SKIPPED_PREFIX}{absent.group(1)}"
    if result.exit_code != 0:
        raise RuntimeError(f"step {step_key} exited {result.exit_code}: {result.error}")
    return result.output


@workflow.defn(name=WORKFLOW_NAME)
class LabFillWorkflow:
    @workflow.run
    async def run(self, plan_json: str) -> str:
        plan = ModelLabFillTemporalPlan.model_validate_json(plan_json)
        wf_id = workflow.info().workflow_id
        retry = RetryPolicy(
            maximum_attempts=plan.max_attempts,
            initial_interval=timedelta(seconds=plan.retry_initial_seconds),
            backoff_coefficient=2.0,
        )
        outputs: list[str] = []
        for step, argv, stdin in (
            ("plan", plan.plan_argv, ""),
            ("launch", plan.launch_argv, None),
        ):
            outputs.append(
                await workflow.execute_activity(
                    LAB_FILL_STEP,
                    args=[
                        list(argv),
                        f"{wf_id}/{step}",
                        stdin if stdin is not None else outputs[0],
                        plan.step_env,
                    ],
                    task_queue=plan.task_queue,
                    start_to_close_timeout=timedelta(
                        seconds=plan.activity_timeout_seconds
                    ),
                    schedule_to_start_timeout=lab_fill_bounds.ACTIVITY_SCHEDULE_TO_START,
                    heartbeat_timeout=timedelta(seconds=60),
                    retry_policy=retry,
                    result_type=str,
                )
            )
            if outputs[0].startswith(SKIPPED_PREFIX):
                outputs.append("")
                break
        return ModelLabFillRunResult(
            workflow_id=wf_id, plan_output=outputs[0], launch_output=outputs[1]
        ).model_dump_json()
