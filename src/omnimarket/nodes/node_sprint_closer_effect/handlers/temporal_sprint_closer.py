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
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from omnimarket.models.temporal_run_bounds import ACTIVITY_SCHEDULE_TO_START
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
        ProtocolSprintCloserSources,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        EnumCloserAction,
        EnumCloserVerdict,
        ModelSprintCloserPlan,
        ModelSprintCloserRunResult,
        ModelSprintCloserTicketList,
        ModelTicketOutcome,
        readings_owed_of,
    )

WORKFLOW_NAME = "SprintCloserWorkflow"
LIST_ACTIVITY = "sprint_closer_list_tickets"
TICKET_ACTIVITY = "sprint_closer_ticket"
SEEN_RUNNING_SIGNAL = "seen_running"
TASK_QUEUE_DEFAULT = "onex-sprint-closer"


class SprintCloserActivities:
    """The two activities, bound to the sources they read and write through."""

    def __init__(self, sources: ProtocolSprintCloserSources) -> None:
        self._sources = sources

    @activity.defn(name=LIST_ACTIVITY)
    def list_tickets(self, plan_json: str) -> str:
        selection = self._sources.list_tickets(
            ModelSprintCloserPlan.model_validate_json(plan_json)
        )
        return ModelSprintCloserTicketList(
            **selection.model_dump(),
            batch_width=self._sources.batch_width,
            run_budget_seconds=self._sources.run_budget_seconds,
        ).model_dump_json()

    @activity.defn(name=TICKET_ACTIVITY)
    def run_ticket(self, plan_json: str, ticket_id: str) -> str:
        plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        return self._sources.run_ticket(plan, ticket_id).model_dump_json()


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
        retry = RetryPolicy(
            maximum_attempts=plan.activity_max_attempts,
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
        return ModelSprintCloserRunResult(
            workflow_id=workflow.info().workflow_id,
            trigger=plan.trigger,
            seen_running_marks=tuple(self._marks),
            outcomes=tuple(outcomes),
            not_reached=tuple(not_reached),
            listed=listed.listed,
            left_out=listed.left_out,
            list_read_at=listed.list_read_at,
            list_unread=listed.list_unread,
            readings_owed=readings_owed_of(outcomes),
        ).model_dump_json()
