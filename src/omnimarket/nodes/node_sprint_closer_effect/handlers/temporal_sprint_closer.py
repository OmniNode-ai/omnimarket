# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sprint closer as a Temporal workflow: one activity lists the open tickets, then one activity per ticket,
in batches.

The workflow body orders the activities and holds no other logic: each ticket activity reads the ticket, runs
dod_verify, reads the integration ledger, calls the one eligibility rule and writes the decision. A ticket activity
that fails is retried by Temporal on its own; the tickets already finished are in the run's history and never run
again, and a ticket that fails its last attempt is recorded in the decision list with its error while the run goes on.
The list activity gives the order and the worker's limits; the workflow reads ``batch_width`` tickets at a time,
starts no batch once ``run_budget_seconds`` have passed since the run started, and names the tickets it did not reach. A run is started by the 2-hour schedule or by a SEEN RUNNING mark (signal-with-start, one workflow per change).

At its end the run asks ``node_closer_run_verdict_compute`` whether it is completed, degraded or failed and carries
the answer in its result. A failed answer ends the workflow as failed, with the whole result, every ticket's outcome
included, in the failure's details.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Protocol

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from omnimarket.models.closer_run_verdict import (
        ModelCloserRunVerdictRequest,
        ModelCloserRunVerdictResult,
    )
    from omnimarket.models.temporal_run_bounds import ACTIVITY_SCHEDULE_TO_START
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        claim_workflow_id,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
        ProtocolSprintCloserSources,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        EnumCloserAction,
        EnumCloserVerdict,
        EnumLiveWriteRefusal,
        ModelSprintCloserPlan,
        ModelSprintCloserRunResult,
        ModelSprintCloserTicketList,
        ModelTicketOutcome,
        readings_owed_of,
        run_verdict_request_of,
    )

WORKFLOW_NAME = "SprintCloserWorkflow"
LIST_ACTIVITY = "sprint_closer_list_tickets"
TICKET_ACTIVITY = "sprint_closer_ticket"
RUN_VERDICT_ACTIVITY = "sprint_closer_run_verdict"
# Marks in a run's history that it asks for the run verdict; a run recorded without it replays as it ran.
RUN_VERDICT_PATCH = "sprint-closer-run-verdict"
RUN_FAILED_TYPE = "SprintCloserRunFailed"
CLAIM_REFUSED_TYPE = "SprintCloserClaimRefused"
SEEN_RUNNING_SIGNAL = "seen_running"
TASK_QUEUE_DEFAULT = "onex-sprint-closer"


class ProtocolCloserRunVerdictNode(Protocol):
    """``node_closer_run_verdict_compute``'s entry, asked for one run's answer."""

    def handle(
        self, request: ModelCloserRunVerdictRequest
    ) -> ModelCloserRunVerdictResult: ...


class SprintCloserActivities:
    """The three activities, bound to the sources they read and write through and to the run verdict node."""

    def __init__(
        self,
        sources: ProtocolSprintCloserSources,
        verdict_node: ProtocolCloserRunVerdictNode,
    ) -> None:
        self._sources = sources
        self._verdict_node = verdict_node

    @activity.defn(name=RUN_VERDICT_ACTIVITY)
    def run_verdict(self, request_json: str) -> str:
        request = ModelCloserRunVerdictRequest.model_validate_json(request_json)
        return self._verdict_node.handle(request).model_dump_json()

    @activity.defn(name=LIST_ACTIVITY)
    def list_tickets(self, plan_json: str) -> str:
        ids = self._sources.list_ticket_ids(
            ModelSprintCloserPlan.model_validate_json(plan_json)
        )
        return ModelSprintCloserTicketList(
            ticket_ids=tuple(ids),
            batch_width=self._sources.batch_width,
            run_budget_seconds=self._sources.run_budget_seconds,
        ).model_dump_json()

    @activity.defn(name=TICKET_ACTIVITY)
    def run_ticket(self, plan_json: str, ticket_id: str) -> str:
        plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        # A live run with no claim reaches the ticket system through a caller that refuses every write.
        refusal = (
            None
            if plan.dry_run or plan.claim is None
            else _activity_refusal(plan, ticket_id)
        )
        if refusal is not None:
            return ModelTicketOutcome(
                ticket_id=ticket_id,
                verdict=EnumCloserVerdict.LEAVE,
                action=EnumCloserAction.NO_CHANGE,
                dry_run=False,
                write_refusal=refusal[0],
                write_refusal_detail=f"{ticket_id}: {refusal[1]}",
            ).model_dump_json()
        return self._sources.run_ticket(plan, ticket_id).model_dump_json()


def _claim_refusal(
    plan: ModelSprintCloserPlan, workflow_id: str
) -> tuple[EnumLiveWriteRefusal, str] | None:
    """Why this workflow may not make a live run of ``plan``; the held record is read again at the send."""
    claim = plan.claim
    if claim is None:
        return EnumLiveWriteRefusal.CLAIM_REQUIRED, "a live run needs a claim"
    if plan.ticket_ids != (claim.ticket_id,):
        return (
            EnumLiveWriteRefusal.CLAIM_NOT_HELD,
            "a live run names the claim's ticket exactly once and no other",
        )
    if workflow_id != claim_workflow_id(claim):
        return (
            EnumLiveWriteRefusal.CLAIM_NOT_HELD,
            "this workflow was not started for the claim",
        )
    return None


def _activity_refusal(
    plan: ModelSprintCloserPlan, ticket_id: str
) -> tuple[EnumLiveWriteRefusal, str] | None:
    """The activity's own check, made on a direct run, a replay and a reset too."""
    try:
        info = activity.info()
    except RuntimeError:
        return EnumLiveWriteRefusal.CLAIM_NOT_HELD, "not run by the claim's workflow"
    refusal = _claim_refusal(plan, info.workflow_id or "")
    if refusal is None and plan.ticket_ids != (ticket_id,):
        return EnumLiveWriteRefusal.CLAIM_NOT_HELD, "the claim names another ticket"
    if refusal is None and info.attempt != 1:
        return EnumLiveWriteRefusal.REQUEST_ALREADY_SENT, "a second attempt"
    return refusal


@workflow.defn(name=WORKFLOW_NAME)
class SprintCloserWorkflow:
    def __init__(self) -> None:
        self._marks: list[str] = []

    @workflow.signal(name=SEEN_RUNNING_SIGNAL)
    def seen_running(self, change: str) -> None:
        self._marks.append(change)

    @workflow.run
    async def run(self, plan_json: str) -> str:
        plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        if not plan.dry_run and plan.claim is not None:
            refusal = _claim_refusal(plan, workflow.info().workflow_id)
            if refusal is not None:
                raise ApplicationError(
                    f"sprint closer live run refused: {refusal[1]}",
                    type=CLAIM_REFUSED_TYPE,
                    non_retryable=True,
                )
        # A claimed run has one attempt and no retry above it: a lost answer is an unknown outcome.
        attempts = plan.activity_max_attempts if plan.claim is None else 1
        retry = RetryPolicy(
            maximum_attempts=attempts,
            initial_interval=timedelta(seconds=plan.retry_initial_seconds),
            backoff_coefficient=2.0,
        )
        timeout = timedelta(seconds=plan.activity_timeout_seconds)
        listed_raw: str = await workflow.execute_activity(
            LIST_ACTIVITY,
            args=[plan_json],
            start_to_close_timeout=timeout,
            schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
            retry_policy=retry,
            result_type=str,
        )
        listed = ModelSprintCloserTicketList.model_validate_json(listed_raw)
        ids = list(listed.ticket_ids)

        async def read(ticket_id: str) -> ModelTicketOutcome:
            try:
                raw: str = await workflow.execute_activity(
                    TICKET_ACTIVITY,
                    args=[plan_json, ticket_id],
                    start_to_close_timeout=timeout,
                    schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                    retry_policy=retry,
                    result_type=str,
                )
            except ActivityError as exc:
                # The ticket activity used all its attempts. Record it and go on: one unreadable ticket must not
                # end the run before the other tickets are read or leave the run with no decision list.
                cause = exc.cause or exc
                return ModelTicketOutcome(
                    ticket_id=ticket_id,
                    verdict=EnumCloserVerdict.LEAVE,
                    action=EnumCloserAction.NO_CHANGE,
                    missing=("ticket activity failed after its last attempt",),
                    dry_run=plan.dry_run,
                    error=str(cause)[:500],
                )
            return ModelTicketOutcome.model_validate_json(raw)

        budget = timedelta(seconds=listed.run_budget_seconds)
        outcomes: list[ModelTicketOutcome] = []
        not_reached: list[str] = []
        for start in range(0, len(ids), listed.batch_width):
            if workflow.now() - workflow.info().start_time >= budget:
                not_reached = ids[start:]
                break
            batch = ids[start : start + listed.batch_width]
            outcomes.extend(await asyncio.gather(*(read(i) for i in batch)))
        verdict: ModelCloserRunVerdictResult | None = None
        if workflow.patched(RUN_VERDICT_PATCH):
            # Every ticket's activity has ended by here, so each outcome is in the history before the run can fail.
            request = run_verdict_request_of(ids, outcomes, not_reached)
            answered: str = await workflow.execute_activity(
                RUN_VERDICT_ACTIVITY,
                args=[request.model_dump_json()],
                start_to_close_timeout=timeout,
                schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                retry_policy=retry,
                result_type=str,
            )
            verdict = ModelCloserRunVerdictResult.model_validate_json(answered)
        result = ModelSprintCloserRunResult(
            workflow_id=workflow.info().workflow_id,
            trigger=plan.trigger,
            seen_running_marks=tuple(self._marks),
            outcomes=tuple(outcomes),
            not_reached=tuple(not_reached),
            readings_owed=readings_owed_of(outcomes),
            run_verdict=verdict,
        )
        if verdict is not None and verdict.verdict == "failed":
            # A failed workflow has no result, so the failure carries it.
            shared = (
                f", every error: {verdict.common_error}" if verdict.common_error else ""
            )
            raise ApplicationError(
                f"sprint closer run failed: {verdict.reason}: checked={verdict.checked} "
                f"errored={verdict.errored} not_reached={verdict.unreached}{shared}",
                result.model_dump_json(),
                type=RUN_FAILED_TYPE,
                non_retryable=True,
            )
        return result.model_dump_json()
