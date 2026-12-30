# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Temporal workflow and its one activity for the landing pass.

One pass at a time: a pass is started under the declared workflow id with the conflict policy FAIL, so a start while a
pass with that id is running starts nothing and says so. The workflow body orders the steps; it holds no landing
logic. The decide step runs the landing bus tick node for one tick (its lease, its facts, its decision node). When the
plan acts, each action of a declared kind is one act step, in order; the act command records an intent mark before it
runs and a done mark after, so a pass whose worker dies is taken up by the next worker and no merge runs twice.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy, WorkflowIDConflictPolicy
from temporalio.exceptions import ActivityError, CancelledError

with workflow.unsafe.imports_passed_through():
    from omnimarket.models.superseded_run.model_superseded_run_sweep_shadow import (
        ModelSupersededRunSweepShadowRecord,
    )
    from omnimarket.models.temporal_run_bounds import (
        ACTIVITY_SCHEDULE_TO_START,
        DEFAULT_EXECUTION_TIMEOUT,
    )
    from omnimarket.nodes.node_landing_temporal_workflow.handlers.step_runner import (
        run_step_process,
    )
    from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_shadow import (
        ModelLandingShadowPlan,
        ModelLandingShadowReport,
        ModelLandingShadowStepInput,
        ModelLandingShadowTickAnswer,
        build_report,
    )
    from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_temporal import (
        ModelLandingPassActAnswer,
        ModelLandingPassAction,
        ModelLandingPassDecision,
        ModelLandingPassPlan,
        ModelLandingPassResult,
        ModelLandingPassStart,
        ModelLandingPassStepInput,
    )

WORKFLOW_NAME = "LandingPassWorkflow"
ACTIVITY_NAME = "landing_pass_step"
PASS_RUNNING = "pass_running"
SHADOW_WORKFLOW_NAME = "LandingShadowWorkflow"
SHADOW_ACTIVITY_NAME = "landing_shadow_step"


class LandingPassStepActivity:
    """The one activity. The worker hands in its environment, so no handler reads the process environment itself."""

    def __init__(self, base_env: Mapping[str, str]) -> None:
        self._base_env = dict(base_env)

    @activity.defn(name=ACTIVITY_NAME)
    async def landing_pass_step(self, argv: list[str], step_input_json: str) -> str:
        """Run one step's node command; its last output line is the step's answer. A non-zero exit fails the attempt."""
        step_input = ModelLandingPassStepInput.model_validate_json(step_input_json)
        result = await run_step_process(
            tuple(argv),
            step_input_json,
            step_name=step_input.step,
            step_key=step_input.step_key,
            attempt=activity.info().attempt,
            base_env=self._base_env,
            heartbeat=lambda: activity.heartbeat(step_input.step_key),
        )
        if result.exit_code != 0:
            raise RuntimeError(
                f"step {step_input.step_key} exited {result.exit_code}: {result.error}"
            )
        return result.output


class LandingShadowStepActivity:
    """The shadow's one activity: one tick's decision compared with the live decide function; it acts on nothing."""

    def __init__(self, base_env: Mapping[str, str]) -> None:
        self._base_env = dict(base_env)

    @activity.defn(name=SHADOW_ACTIVITY_NAME)
    async def landing_shadow_step(self, argv: list[str], step_input_json: str) -> str:
        step_input = ModelLandingShadowStepInput.model_validate_json(step_input_json)
        result = await run_step_process(
            tuple(argv),
            step_input_json,
            step_name="shadow",
            step_key=step_input.step_key,
            attempt=activity.info().attempt,
            base_env=self._base_env,
            heartbeat=lambda: activity.heartbeat(step_input.step_key),
        )
        if result.exit_code != 0:
            raise RuntimeError(
                f"step {step_input.step_key} exited {result.exit_code}: {result.error}"
            )
        return result.output


@workflow.defn(name=SHADOW_WORKFLOW_NAME)
class LandingShadowWorkflow:
    """One shadow tick after another over the recorded snapshot; the report counts matches and names each difference.

    The workflow has no act step: it can only decide.
    """

    @workflow.run
    async def run(self, plan_json: str) -> str:
        plan = ModelLandingShadowPlan.model_validate_json(plan_json)
        info = workflow.info()
        answers: list[ModelLandingShadowTickAnswer] = []
        for tick in range(1, plan.ticks + 1):
            step_input = ModelLandingShadowStepInput(
                step_key=f"{info.workflow_id}/{info.run_id}/shadow/{tick}",
                tick=tick,
                snapshot_path=plan.snapshot_path,
                fair_share=plan.fair_share,
            )
            raw = await workflow.execute_activity(
                SHADOW_ACTIVITY_NAME,
                args=[list(plan.step), step_input.model_dump_json()],
                start_to_close_timeout=timedelta(seconds=plan.step_timeout_seconds),
                schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                heartbeat_timeout=timedelta(seconds=60),
                retry_policy=RetryPolicy(
                    maximum_attempts=plan.step_max_attempts,
                    initial_interval=timedelta(seconds=5),
                    backoff_coefficient=2.0,
                ),
            )
            answers.append(ModelLandingShadowTickAnswer.model_validate_json(str(raw)))
        report: ModelLandingShadowReport = build_report(answers)
        return report.model_dump_json()


@workflow.defn(name=WORKFLOW_NAME)
class LandingPassWorkflow:
    """decide (the bus tick node) -> one act step per action of a declared kind, when the plan acts.

    A plan with a sweep shadow step then runs it for the decided controller tick, and a plan with a contract heal
    step runs that last; a failure of either is recorded in the result and never fails the pass.
    """

    @workflow.run
    async def run(self, plan_json: str) -> str:
        plan = ModelLandingPassPlan.model_validate_json(plan_json)
        info = workflow.info()
        wf_id, run_id = info.workflow_id, info.run_id

        async def step(
            name: str,
            argv: tuple[str, ...],
            action: ModelLandingPassAction | None,
            *,
            tick: int | None = None,
            timeout_seconds: int | None = None,
            max_attempts: int | None = None,
        ) -> str:
            step_input = ModelLandingPassStepInput(
                step=name.split("/", 1)[0],
                step_key=f"{wf_id}/{run_id}/{name}",
                workflow_id=wf_id,
                run_id=run_id,
                action=action,
                tick=tick,
            )
            return str(
                await workflow.execute_activity(
                    ACTIVITY_NAME,
                    args=[list(argv), step_input.model_dump_json()],
                    start_to_close_timeout=timedelta(
                        seconds=timeout_seconds or plan.step_timeout_seconds
                    ),
                    schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                    heartbeat_timeout=timedelta(seconds=60),
                    retry_policy=RetryPolicy(
                        maximum_attempts=max_attempts or plan.step_max_attempts,
                        initial_interval=timedelta(seconds=5),
                        backoff_coefficient=2.0,
                    ),
                )
            )

        decision = ModelLandingPassDecision.model_validate_json(
            await step("decide", plan.steps.decide, None)
        )
        acted: list[ModelLandingPassActAnswer] = []
        if plan.act_enabled:
            chosen = [a for a in decision.actions if a.kind in plan.act_kinds]
            for n, action in enumerate(chosen, start=1):
                acted.append(
                    ModelLandingPassActAnswer.model_validate_json(
                        await step(f"act/{n}", plan.steps.act, action)
                    )
                )
        shadow: ModelSupersededRunSweepShadowRecord | None = None
        if plan.steps.sweep_shadow and decision.tick is not None:
            try:
                shadow = ModelSupersededRunSweepShadowRecord.model_validate_json(
                    await step(
                        "sweep_shadow",
                        plan.steps.sweep_shadow,
                        None,
                        tick=decision.tick,
                        timeout_seconds=plan.sweep_shadow_timeout_seconds,
                        max_attempts=plan.sweep_shadow_max_attempts,
                    )
                )
            except ActivityError as exc:
                if isinstance(exc.cause, CancelledError):
                    raise
                shadow = ModelSupersededRunSweepShadowRecord(
                    tick=decision.tick,
                    step_key=f"{wf_id}/{run_id}/sweep_shadow",
                    status="error",
                    detail=str(exc.cause)[:300],
                )
        healed = ""
        if plan.steps.contract_heal:
            try:
                healed = await step(
                    "contract_heal",
                    plan.steps.contract_heal,
                    None,
                    tick=decision.tick,
                )
            except ActivityError as exc:
                if isinstance(exc.cause, CancelledError):
                    raise
                healed = f"error: {str(exc.cause)[:300]}"
        return ModelLandingPassResult(
            contract_heal=healed,
            sweep_shadow=shadow,
            workflow_id=wf_id,
            run_id=run_id,
            act_enabled=plan.act_enabled,
            decision=decision,
            acted=tuple(acted),
        ).model_dump_json()


async def _start(
    client: Any,
    workflow_name: str,
    plan_json: str,
    *,
    workflow_id: str,
    task_queue: str,
    execution_timeout: timedelta,
) -> ModelLandingPassStart:
    """Start one run under ``workflow_id``; while one with that id runs, start nothing and answer ``pass_running``."""
    from temporalio.exceptions import WorkflowAlreadyStartedError

    try:
        handle = await client.start_workflow(
            workflow_name,
            plan_json,
            id=workflow_id,
            task_queue=task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            execution_timeout=execution_timeout,
        )
    except WorkflowAlreadyStartedError as exc:
        return ModelLandingPassStart(
            started=False,
            workflow_id=workflow_id,
            run_id=str(getattr(exc, "run_id", "") or ""),
            detail=PASS_RUNNING,
        )
    return ModelLandingPassStart(
        started=True,
        workflow_id=workflow_id,
        run_id=str(handle.result_run_id or ""),
        detail="started",
    )


async def start_pass(
    client: Any,
    plan: ModelLandingPassPlan,
    *,
    workflow_id: str,
    task_queue: str,
    execution_timeout: timedelta = DEFAULT_EXECUTION_TIMEOUT,
) -> ModelLandingPassStart:
    """Start one pass under ``workflow_id``; while a pass with that id runs, start nothing and answer ``pass_running``."""
    return await _start(
        client,
        WORKFLOW_NAME,
        plan.model_dump_json(),
        workflow_id=workflow_id,
        task_queue=task_queue,
        execution_timeout=execution_timeout,
    )


async def start_shadow(
    client: Any,
    plan: ModelLandingShadowPlan,
    *,
    workflow_id: str,
    task_queue: str,
    execution_timeout: timedelta = DEFAULT_EXECUTION_TIMEOUT,
) -> ModelLandingPassStart:
    """Start one shadow run under ``workflow_id``; while one with that id runs, start nothing."""
    return await _start(
        client,
        SHADOW_WORKFLOW_NAME,
        plan.model_dump_json(),
        workflow_id=workflow_id,
        task_queue=task_queue,
        execution_timeout=execution_timeout,
    )
