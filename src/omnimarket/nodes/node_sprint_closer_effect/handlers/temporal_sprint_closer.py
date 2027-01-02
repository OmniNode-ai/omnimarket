# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sprint closer as a Temporal workflow: one activity lists the open tickets, then one activity per ticket,
in places.

The workflow body orders the activities and holds no other logic: each ticket activity reads the ticket, runs
dod_verify, reads the integration ledger, calls the one eligibility rule and writes the decision. A ticket activity
that fails is retried by Temporal on its own; the tickets already finished are in the run's history and never run
again, and a ticket that fails its last attempt is recorded in the decision list with its error while the run goes on.
The list activity gives the order and the worker's limits; the workflow holds ``batch_width`` places, each taking the
next ticket as soon as it is free, starts no ticket once ``run_budget_seconds`` have passed since the run started, and
names the tickets it did not start. A ticket activity sends a heartbeat from beside the read, so a read cut by an ended
worker starts again after the heartbeat limit, while a read that passes its own time limit is not read again in that
run. A run is started by the 2-hour schedule or by a SEEN RUNNING mark (signal-with-start, one workflow per change).

At its end the run asks ``node_closer_run_verdict_compute`` whether it is completed, degraded or failed and carries
the answer in its result. A failed answer ends the workflow as failed, with the whole result, every ticket's outcome
included, in the failure's details.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Protocol

from pydantic import ValidationError
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, TimeoutType
from temporalio.exceptions import TimeoutError as ActivityTimeoutError

with workflow.unsafe.imports_passed_through():
    from omnimarket.handlers.operating_limits import LimitsUnreadError
    from omnimarket.models.closer_run_verdict import (
        ModelCloserRunVerdictRequest,
        ModelCloserRunVerdictResult,
    )
    from omnimarket.models.readings_owed import ModelReadingsOwedList
    from omnimarket.models.temporal_run_bounds import ACTIVITY_SCHEDULE_TO_START
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        claim_workflow_id,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
        ProtocolSprintCloserSources,
        readings_owed_held_reason,
        readings_owed_publication_error,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ACCEPT_RECORDED_OWNERS,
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
PUBLISH_OWED_ACTIVITY = "sprint_closer_publish_readings_owed"
# Marks in a run's history that it publishes its list of owed readings.
PUBLISH_OWED_PATCH = "sprint-closer-publish-readings-owed"
# Marks a dry run that publishes no list; one recorded without it replays with its publication.
DRY_RUN_SENDS_NOTHING_PATCH = "sprint-closer-dry-run-sends-nothing"
# Marks a run that reads in places; a run recorded without it goes on in batches, as it started.
TICKET_SLOTS_PATCH = "sprint-closer-ticket-slots"
# The server's name for a start-to-close time-out in a retry policy: a heartbeat time-out stays retried.
READ_PAST_ITS_LIMIT = "TemporalTimeout:StartToClose"
RUN_FAILED_TYPE = "SprintCloserRunFailed"
CLAIM_REFUSED_TYPE = "SprintCloserClaimRefused"
# The stored or given plan was refused: nothing was listed.
PLAN_REFUSED_TYPE = "SprintCloserPlanRefused"
# A run recorded before a plan could be refused replays past the refusal; see the workflow's first step.
PLAN_REFUSAL_PATCH = "sprint-closer-plan-refusal"
LIMITS_UNREAD_TYPE = "SprintCloserLimitsUnread"
SEEN_RUNNING_SIGNAL = "seen_running"
TASK_QUEUE_DEFAULT = "onex-sprint-closer"


class ProtocolCloserRunVerdictNode(Protocol):
    """``node_closer_run_verdict_compute``'s entry, asked for one run's answer."""

    def handle(
        self, request: ModelCloserRunVerdictRequest
    ) -> ModelCloserRunVerdictResult: ...


@contextlib.contextmanager
def _beating(ticket_id: str, interval: float, limit: float) -> Iterator[None]:
    """Heartbeat from a thread beside a read that blocks its own, until the read ends or has run for ``limit``.

    Past the limit no beat is sent, so a hung read is never reported alive.
    """
    ended = threading.Event()
    deadline = time.monotonic() + limit

    def beat() -> None:
        while time.monotonic() < deadline:
            activity.heartbeat(ticket_id)
            if ended.wait(interval):
                return

    # The activity's context does not follow into a new thread by itself.
    beater = threading.Thread(
        target=contextvars.copy_context().run, args=(beat,), daemon=True
    )
    beater.start()
    try:
        yield
    finally:
        ended.set()
        beater.join()


class SprintCloserActivities:
    """The four activities, bound to the sources they read and write through and to the run verdict node."""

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

    @activity.defn(name=PUBLISH_OWED_ACTIVITY)
    def publish_readings_owed(self, list_json: str) -> str:
        owed = ModelReadingsOwedList.model_validate_json(list_json)
        return readings_owed_publication_error(self._sources, owed) or ""

    @activity.defn(name=LIST_ACTIVITY)
    def list_tickets(self, plan_json: str) -> str:
        try:
            # A reader of this run's own, so a limit stored since the worker started counts.
            limits = self._sources.start_run(own_reader=True)
        except LimitsUnreadError as exc:
            # Nothing of any ticket has been read: the run ends here, naming the unread keys.
            raise ApplicationError(
                str(exc), type=LIMITS_UNREAD_TYPE, non_retryable=True
            ) from None
        # Read before the list, so a value that is not stored refuses before any ticket is read.
        ticket_limits = self._sources.ticket_read_limits()
        plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        selection = self._sources.list_tickets(
            plan.model_copy(update={"limits": limits})
        )
        return ModelSprintCloserTicketList(
            **selection.model_dump(),
            batch_width=limits.batch_width,
            run_budget_seconds=limits.run_budget_s,
            publish_max_attempts=self._sources.publish_max_attempts,
            heartbeat_timeout_seconds=ticket_limits.activity_heartbeat_timeout_seconds,
            heartbeat_interval_seconds=ticket_limits.activity_heartbeat_interval_seconds,
            limits=limits,
        ).model_dump_json()

    # A cancelled or timed-out read is not interrupted part way through its writes: its own limits end it.
    @activity.defn(name=TICKET_ACTIVITY, no_thread_cancel_exception=True)
    def run_ticket(
        self, plan_json: str, ticket_id: str, beat_interval: float | None = None
    ) -> str:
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
        # The interval comes from the run, read with the silence it must stay under, so a record changed or aged out
        # mid-run touches no read of this run. A run in batches passes none and needs no stored value to end.
        beating: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
        if beat_interval is not None:
            beating = _beating(ticket_id, beat_interval, plan.activity_timeout_seconds)
        with beating:
            return self._sources.run_ticket(plan, ticket_id).model_dump_json()


def _claim_refusal(
    plan: ModelSprintCloserPlan, workflow_id: str
) -> tuple[EnumLiveWriteRefusal, str] | None:
    """Why this workflow may not make a live run of ``plan``; the held record is read again at the send."""
    claim = plan.claim
    if claim is None:
        return EnumLiveWriteRefusal.NO_CLAIM, "a live run needs a claim"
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
        try:
            plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        except ValidationError as exc:
            # Any other error here is retried as a workflow task, so a schedule's stored plan would never say why.
            if workflow.patched(PLAN_REFUSAL_PATCH):
                raise ApplicationError(
                    f"sprint closer plan refused: {exc}",
                    type=PLAN_REFUSED_TYPE,
                    non_retryable=True,
                ) from None
            # An open run from before the refusal: failing it here would not match its history and would leave it
            # stuck, holding back later scheduled starts. It replays; its remaining activities refuse the plan.
            plan = ModelSprintCloserPlan.model_validate_json(
                plan_json, context={ACCEPT_RECORDED_OWNERS: True}
            )
        if not plan.dry_run and plan.claim is not None:
            refusal = _claim_refusal(plan, workflow.info().workflow_id)
            if refusal is not None:
                raise ApplicationError(
                    f"sprint closer live run refused: {refusal[1]}",
                    type=CLAIM_REFUSED_TYPE,
                    non_retryable=True,
                )
        # A claimed run has one attempt and no retry above it: a lost answer is an unknown outcome.
        ticket_attempts = plan.activity_max_attempts if plan.claim is None else 1
        retry = RetryPolicy(
            maximum_attempts=ticket_attempts,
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
        if listed.list_unread:
            # Nothing of any ticket has been read, and no list of owed readings replaces the last one.
            raise ApplicationError(
                f"sprint closer run failed: ticket list unread: {listed.list_unread}",
                ModelSprintCloserRunResult(
                    workflow_id=workflow.info().workflow_id,
                    trigger=plan.trigger,
                    seen_running_marks=tuple(self._marks),
                    list_unread=listed.list_unread,
                ).model_dump_json(),
                type=RUN_FAILED_TYPE,
                non_retryable=True,
            )
        ids = list(listed.ticket_ids)
        if listed.limits is not None:
            plan_json = plan.model_copy(
                update={"limits": listed.limits}
            ).model_dump_json()
        in_places = workflow.patched(TICKET_SLOTS_PATCH)
        heartbeat: timedelta | None = None
        beat_args: list[float] = []
        ticket_retry = retry
        if in_places:
            if (
                listed.heartbeat_timeout_seconds is not None
                and listed.heartbeat_interval_seconds is not None
            ):
                heartbeat = timedelta(seconds=listed.heartbeat_timeout_seconds)
                beat_args = [listed.heartbeat_interval_seconds]
            ticket_retry = dataclasses.replace(
                retry, non_retryable_error_types=[READ_PAST_ITS_LIMIT]
            )

        async def read(ticket_id: str) -> ModelTicketOutcome:
            try:
                raw: str = await workflow.execute_activity(
                    TICKET_ACTIVITY,
                    args=[plan_json, ticket_id, *beat_args],
                    start_to_close_timeout=timeout,
                    schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                    heartbeat_timeout=heartbeat,
                    retry_policy=ticket_retry,
                    result_type=str,
                )
            except ActivityError as exc:
                # The ticket activity used all its attempts. Record it and go on: one unreadable ticket must not
                # end the run before the other tickets are read or leave the run with no decision list.
                cause = exc.cause or exc
                missing = "ticket activity failed after its last attempt"
                error = str(cause)
                if (
                    in_places
                    and isinstance(cause, ActivityTimeoutError)
                    and cause.type == TimeoutType.START_TO_CLOSE
                ):
                    missing = "ticket read passed its time limit"
                    error = (
                        f"ticket read passed its time limit of {plan.activity_timeout_seconds} s; "
                        "not read again in this run"
                    )
                return ModelTicketOutcome(
                    ticket_id=ticket_id,
                    verdict=EnumCloserVerdict.LEAVE,
                    action=EnumCloserAction.NO_CHANGE,
                    missing=(missing,),
                    dry_run=plan.dry_run,
                    error=error[:500],
                )
            return ModelTicketOutcome.model_validate_json(raw)

        budget = timedelta(seconds=listed.run_budget_seconds)
        outcomes: list[ModelTicketOutcome] = []
        not_reached: list[str] = []
        if in_places:
            read_at: dict[int, ModelTicketOutcome] = {}
            started = 0

            async def place() -> None:
                nonlocal started
                while (
                    started < len(ids)
                    and workflow.now() - workflow.info().start_time < budget
                ):
                    position = started
                    started += 1
                    read_at[position] = await read(ids[position])

            await asyncio.gather(
                *(place() for _ in range(min(listed.batch_width, len(ids))))
            )
            # Places take tickets in list order, so those never started are the list's tail.
            outcomes = [read_at[position] for position in range(started)]
            not_reached = ids[started:]
        else:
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
        owed = readings_owed_of(outcomes)
        publish_error: str | None = None
        not_sent: str | None = None
        attempts = listed.publish_max_attempts
        if workflow.patched(PUBLISH_OWED_PATCH):
            held = readings_owed_held_reason(plan.dry_run)
            if held is not None and workflow.patched(DRY_RUN_SENDS_NOTHING_PATCH):
                not_sent = held
            elif attempts is None:
                publish_error = (
                    "the run's ticket list was recorded with no publish limit"
                )
            else:
                listing = ModelReadingsOwedList(
                    run_id=workflow.info().workflow_id,
                    finished_at=workflow.now(),
                    trigger=plan.trigger,
                    readings_owed=owed,
                )
                try:
                    publish_error = (
                        await workflow.execute_activity(
                            PUBLISH_OWED_ACTIVITY,
                            args=[listing.model_dump_json()],
                            start_to_close_timeout=timeout,
                            schedule_to_start_timeout=ACTIVITY_SCHEDULE_TO_START,
                            retry_policy=RetryPolicy(maximum_attempts=attempts),
                            result_type=str,
                        )
                        or None
                    )
                except ActivityError as exc:
                    publish_error = str(exc.cause or exc)[:500]
        result = ModelSprintCloserRunResult(
            workflow_id=workflow.info().workflow_id,
            trigger=plan.trigger,
            seen_running_marks=tuple(self._marks),
            outcomes=tuple(outcomes),
            not_reached=tuple(not_reached),
            listed=listed.listed,
            left_out=listed.left_out,
            list_read_at=listed.list_read_at,
            readings_owed=owed,
            readings_owed_publish_error=publish_error,
            readings_owed_not_sent_reason=not_sent,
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
