# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Temporal orchestration for the hourly prove-running batch.

Every NOT RUNNING line the integration pass published is read and ends in exactly one result row: proven (carrying its
reading), blocked (carrying its owner) or next-step (carrying the one next step). The change's own workflow writes the
row of a change it proves or alarms on; the batch writes the row of every other line (an earlier batch already started
it, its merge sha was unread, the pass had started its declared number, or its workflow failed). Those rows are written by ONE step at the end of the pass, so a
pass of hundreds of answered lines is one row process and one bus append, not one of each per line. No step starts an
agent: every step is a node command.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import (
    ActivityError,
    ChildWorkflowError,
    WorkflowAlreadyStartedError,
)

with workflow.unsafe.imports_passed_through():
    from omnimarket.models.temporal_run_bounds import (
        ACTIVITY_SCHEDULE_TO_START,
        DEFAULT_EXECUTION_TIMEOUT,
    )
    from omnimarket.nodes.node_prove_running_workflow.handlers.handler_prove_running_rows import (
        alarm_result_kind,
    )
    from omnimarket.nodes.node_prove_running_workflow.handlers.step_runner import (
        run_step_process,
    )
    from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running import (
        WORKFLOW_NAME,
    )
    from omnimarket.nodes.node_prove_running_workflow.models import (
        EnumProveRunningLineCase,
        EnumProveRunningOutcome,
        EnumProveRunningResultKind,
        ModelProveRunningBatchPlan,
        ModelProveRunningBatchResult,
        ModelProveRunningBatchStepInput,
        ModelProveRunningChange,
        ModelProveRunningEarlier,
        ModelProveRunningHostGroups,
        ModelProveRunningLinePayload,
        ModelProveRunningLinesPayload,
        ModelProveRunningLinesWritten,
        ModelProveRunningResult,
        ModelProveRunningStartBatch,
        ModelProveRunningUnresolvedLine,
    )

BATCH_WORKFLOW_NAME = "ProveRunningBatchWorkflow"
BATCH_ACTIVITY_NAME = "prove_running_batch_step"
EARLIER_ACTIVITY_NAME = "prove_running_earlier"
EARLIER_TIMEOUT_SECONDS = 120
PASS_LINE_KEY = "hourly-pass"
PASS_LINE_TARGET = "prove-running-pass"


class _PassBudgetSpentError(Exception):
    """The pass reached the end of its budget while a step was open, or the step failed; the text says which."""


@activity.defn(name=BATCH_ACTIVITY_NAME)
async def prove_running_batch_step(argv: list[str], step_input_json: str) -> str:
    """Run a batch step's node command and return its last line of stdout."""
    step_input = ModelProveRunningBatchStepInput.model_validate_json(step_input_json)
    result = await run_step_process(
        tuple(argv),
        step_input_json,
        step_name=step_input.step,
        step_key=step_input.step_key,
        attempt=activity.info().attempt,
        heartbeat=lambda: activity.heartbeat(step_input.step_key),
    )
    if result.exit_code != 0:
        raise RuntimeError(
            f"step {step_input.step_key} exited {result.exit_code}: {result.error}"
        )
    return result.output


@activity.defn(name=EARLIER_ACTIVITY_NAME)
async def prove_running_earlier(workflow_id: str) -> str:
    """Where the workflow an earlier batch started for this change stands: its status and, once ended, its result."""
    handle = activity.client().get_workflow_handle(workflow_id)
    description = await handle.describe()
    status = description.status.name if description.status else "UNKNOWN"
    result: ModelProveRunningResult | None = None
    if status == "COMPLETED":
        try:
            result = ModelProveRunningResult.model_validate_json(await handle.result())
        except ValueError:
            result = None
    return ModelProveRunningEarlier(
        workflow_id=workflow_id, status=status, result=result
    ).model_dump_json()


def _unresolved_payload(
    line: ModelProveRunningUnresolvedLine,
) -> ModelProveRunningLinePayload:
    """The payload of a line whose merge sha was unread, so no workflow could start for it."""
    return ModelProveRunningLinePayload(
        case=EnumProveRunningLineCase.UNRESOLVED,
        key=line.key,
        target=line.target,
        owner=line.owner,
        next_step=line.next_step,
        detail=line.reason,
    )


@workflow.defn(name=BATCH_WORKFLOW_NAME)
class ProveRunningBatchWorkflow:
    """Read every NOT RUNNING line, start one proof per change, and end every line in one result row."""

    @workflow.run
    async def run(self, plan_json: str) -> str:
        plan = ModelProveRunningBatchPlan.model_validate_json(plan_json)
        info = workflow.info()

        t0 = workflow.time()
        execution = info.execution_timeout
        # No execution timeout (a start that declared none) leaves the pass unbounded, as before.
        reserve = (
            execution.total_seconds() / plan.pass_reserve_divisor if execution else 0
        )
        end = t0 + execution.total_seconds() - reserve if execution else None
        write_timeout = (
            min(
                plan.step_timeout_seconds,
                plan.write_timeout_seconds,
                max(
                    int(reserve // plan.write_max_attempts),
                    plan.write_timeout_floor_seconds,
                ),
            )
            if execution
            else plan.step_timeout_seconds
        )
        write_attempts = (
            plan.write_max_attempts if execution else plan.step_max_attempts
        )
        stage = "read_not_running"

        async def step(
            name: str,
            argv: tuple[str, ...],
            payload: str = "",
            written_at: str = "",
            *,
            timeout: int | None = None,
            attempts: int | None = None,
        ) -> str:
            step_input = ModelProveRunningBatchStepInput(
                step=name.split("/", 1)[0],
                step_key=f"{info.workflow_id}/{name}",
                batch_id=info.workflow_id,
                payload=payload,
                written_at=written_at,
            )
            return str(
                await workflow.execute_activity(
                    BATCH_ACTIVITY_NAME,
                    args=[list(argv), step_input.model_dump_json()],
                    start_to_close_timeout=timedelta(
                        seconds=timeout or plan.step_timeout_seconds
                    ),
                    schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                    retry_policy=RetryPolicy(
                        maximum_attempts=attempts or plan.step_max_attempts
                    ),
                )
            )

        def left() -> float | None:
            return None if end is None else max(end - workflow.time(), 0.0)

        async def within_budget(awaitable: Awaitable[str]) -> str:
            """The awaitable's answer, or ``_PassBudgetSpentError`` when the pass budget ends first or the step fails."""
            task = asyncio.ensure_future(awaitable)
            await workflow.wait({task}, timeout=left())
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise _PassBudgetSpentError("spent its budget")
            try:
                return task.result()
            except ActivityError as exc:
                raise _PassBudgetSpentError(
                    f"stopped when its step failed: {exc.cause or exc}"[:300]
                ) from exc

        def budget_spent_payload(
            change: ModelProveRunningChange,
        ) -> ModelProveRunningLinePayload:
            return ModelProveRunningLinePayload(
                case=EnumProveRunningLineCase.PASS_BUDGET_SPENT,
                key=change.key,
                target=change.target,
                owner=change.owner,
                next_step=change.next_step,
                workflow_id=change.workflow_id,
                merge_sha=change.merge_sha,
                detail=f"the hourly pass spent its {int(workflow.time() - t0)} s before this change's workflow ended; stage {stage}",
            )

        def start_cap_payload(
            change: ModelProveRunningChange, cap: int
        ) -> ModelProveRunningLinePayload:
            return ModelProveRunningLinePayload(
                case=EnumProveRunningLineCase.START_CAP,
                key=change.key,
                target=change.target,
                owner=change.owner,
                next_step=change.next_step,
                workflow_id=change.workflow_id,
                merge_sha=change.merge_sha,
                detail=f"the pass starts at most {cap} proofs, oldest merge first",
            )

        async def write_lines(
            lines: tuple[ModelProveRunningLinePayload, ...],
        ) -> list[EnumProveRunningResultKind]:
            """The rows of ``lines``, in as many steps as keep each step input within the declared size."""
            runs: list[list[ModelProveRunningLinePayload]] = [[]]
            size = 0
            for line in lines:
                chars = len(line.model_dump_json())
                if runs[-1] and size + chars > plan.write_payload_max_chars:
                    runs.append([])
                    size = 0
                runs[-1].append(line)
                size += chars
            written_at = workflow.now().strftime("%Y-%m-%dT%H:%M:%SZ")
            results: list[EnumProveRunningResultKind] = []
            for index, run_lines in enumerate(runs):
                answer = await step(
                    f"write_line_result/{index}" if index else "write_line_result",
                    plan.steps.write_line_result,
                    ModelProveRunningLinesPayload(
                        lines=tuple(run_lines)
                    ).model_dump_json(),
                    written_at=written_at,
                    timeout=write_timeout,
                    attempts=write_attempts,
                )
                results.extend(
                    ModelProveRunningLinesWritten.model_validate_json(answer).results
                )
            return results

        async def answer_already_started(
            change: ModelProveRunningChange,
        ) -> ModelProveRunningLinePayload:
            earlier = ModelProveRunningEarlier.model_validate_json(
                await workflow.execute_activity(
                    EARLIER_ACTIVITY_NAME,
                    args=[change.workflow_id],
                    start_to_close_timeout=timedelta(seconds=EARLIER_TIMEOUT_SECONDS),
                    schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                    retry_policy=RetryPolicy(maximum_attempts=plan.step_max_attempts),
                )
            )
            return ModelProveRunningLinePayload(
                case=EnumProveRunningLineCase.ALREADY_STARTED,
                key=change.key,
                target=change.target,
                owner=change.owner,
                next_step=change.next_step,
                workflow_id=change.workflow_id,
                merge_sha=change.merge_sha,
                earlier=earlier,
            )

        async def finish(
            change: ModelProveRunningChange,
            handle: workflow.ChildWorkflowHandle[object, str],
            outcomes: dict[str, str],
        ) -> ModelProveRunningLinePayload | EnumProveRunningResultKind:
            try:
                result = ModelProveRunningResult.model_validate_json(await handle)
            except ChildWorkflowError as exc:
                return ModelProveRunningLinePayload(
                    case=EnumProveRunningLineCase.CHILD_FAILED,
                    key=change.key,
                    target=change.target,
                    owner=change.owner,
                    next_step=change.next_step,
                    workflow_id=change.workflow_id,
                    merge_sha=change.merge_sha,
                    detail=f"{type(exc.cause).__name__ if exc.cause else 'failed'}: {exc.cause or exc}",
                )
            outcomes[change.workflow_id] = result.outcome.value
            return (
                EnumProveRunningResultKind.PROVEN
                if result.outcome is EnumProveRunningOutcome.PROVED
                else alarm_result_kind(change)
            )

        pass_reason = "spent its budget"
        batch: ModelProveRunningStartBatch | None = None
        grouped: ModelProveRunningHostGroups | None = None
        try:
            read_json = await within_budget(
                step("read_not_running", plan.steps.read_not_running)
            )
            batch = ModelProveRunningStartBatch.model_validate_json(read_json)
            stage = "group_by_host"
            grouped = ModelProveRunningHostGroups.model_validate_json(
                await within_budget(
                    step("group_by_host", plan.steps.group_by_host, read_json)
                )
            )
        except _PassBudgetSpentError as exc:
            pass_reason = str(exc)

        started: dict[str, workflow.ChildWorkflowHandle[object, str]] = {}
        changes: dict[str, ModelProveRunningChange] = {}
        already_proven_or_running: list[str] = []
        outcomes: dict[str, str] = {}
        answers: dict[
            str, ModelProveRunningLinePayload | EnumProveRunningResultKind
        ] = {}

        async def settle_earlier(child_id: str) -> None:
            answers[child_id] = await answer_already_started(changes[child_id])

        async def settle_started(
            child_id: str, handle: workflow.ChildWorkflowHandle[object, str]
        ) -> None:
            answers[child_id] = await finish(changes[child_id], handle, outcomes)

        async def run_changes(groups: ModelProveRunningHostGroups) -> None:
            """Start at most ``max_child_starts`` proofs, oldest merge first; every other change takes its row."""
            nonlocal stage
            grouped_changes = {
                change.workflow_id: change
                for group in groups.groups
                for change in group.changes
            }
            # The read step's order is oldest merge first; the groups are by host.
            ordered = [
                grouped_changes[c.workflow_id]
                for c in (batch.changes if batch is not None else ())
            ]
            changes.update({c.workflow_id: c for c in ordered})
            for change in ordered:
                child_id = change.workflow_id
                if len(started) >= groups.max_child_starts:
                    answers[child_id] = start_cap_payload(
                        change, groups.max_child_starts
                    )
                    continue
                try:
                    started[child_id] = await workflow.start_child_workflow(
                        WORKFLOW_NAME,
                        groups.child.plan_for(
                            change, info.workflow_id
                        ).model_dump_json(),
                        id=child_id,
                        id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
                        task_queue=info.task_queue,
                        execution_timeout=DEFAULT_EXECUTION_TIMEOUT,
                        result_type=str,
                    )
                except WorkflowAlreadyStartedError:
                    already_proven_or_running.append(child_id)
            stage = "children"
            await asyncio.gather(
                *[settle_earlier(c) for c in already_proven_or_running],
                *[settle_started(c, h) for c, h in started.items()],
            )

        if grouped is not None:
            stage = "start_children"
            phase = asyncio.ensure_future(run_changes(grouped))
            remaining = left()
            await workflow.wait({phase}, timeout=remaining)
            if not phase.done():
                # What ended before the budget did stands; the cancellation ends the rest as failures that are not theirs.
                settled = dict(answers)
                phase.cancel()
                await asyncio.gather(phase, return_exceptions=True)
                answers.clear()
                answers.update(settled)
            else:
                phase.result()

        # Every line ends in one row. A line whose workflow did not end before the pass budget did is answered by the
        # pass itself, as is every line of a pass that never finished reading or grouping them.
        if grouped is None and batch is not None:
            for change in batch.changes:
                changes.setdefault(change.workflow_id, change)
        unreached = [c for c in changes if c not in answers]
        for child_id in unreached:
            answers[child_id] = budget_spent_payload(changes[child_id])
        unresolved = batch.unresolved if batch is not None else ()
        pass_line: tuple[ModelProveRunningLinePayload, ...] = ()
        if batch is None:
            pass_line = (
                ModelProveRunningLinePayload(
                    case=EnumProveRunningLineCase.PASS_BUDGET_SPENT,
                    key=PASS_LINE_KEY,
                    target=PASS_LINE_TARGET,
                    detail=f"the hourly pass {pass_reason} after {int(workflow.time() - t0)} s in {stage} and read no NOT RUNNING line",
                ),
            )
        rest = [
            *started,
            *(
                c
                for c in changes
                if c not in started and c not in already_proven_or_running
            ),
        ]
        answered: list[ModelProveRunningLinePayload | EnumProveRunningResultKind] = [
            *pass_line,
            *[answers[c] for c in already_proven_or_running],
            *[_unresolved_payload(line) for line in unresolved],
            *[answers[c] for c in rest],
        ]
        order = [
            *(PASS_LINE_KEY for _ in pass_line),
            *(changes[c].key for c in already_proven_or_running),
            *(line.key for line in unresolved),
            *(changes[c].key for c in rest),
        ]
        # A line the batch answers itself is one payload; every such row goes out in one step. The payloads keep the
        # order they were gathered in: earlier starts, unresolved lines, then the new starts whose workflow failed.
        to_write = tuple(
            a for a in answered if isinstance(a, ModelProveRunningLinePayload)
        )
        written_kinds: list[EnumProveRunningResultKind] = (
            await write_lines(to_write) if to_write else []
        )
        kinds = [
            written_kinds.pop(0) if isinstance(a, ModelProveRunningLinePayload) else a
            for a in answered
        ]
        results = {key: kind.value for key, kind in zip(order, kinds, strict=True)}
        return ModelProveRunningBatchResult(
            batch_id=info.workflow_id,
            read_changes=len(batch.changes) if batch is not None else 0,
            hosts={group.host: len(group.changes) for group in grouped.groups}
            if grouped is not None
            else {},
            started=tuple(started),
            already_proven_or_running=tuple(already_proven_or_running),
            outcomes=outcomes,
            lines_read=batch.lines_read if batch is not None else 0,
            results_written=len(results),
            results=results,
        ).model_dump_json()
