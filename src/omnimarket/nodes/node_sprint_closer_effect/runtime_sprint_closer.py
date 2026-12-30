# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI of the sprint closer effect node.

worker         run the Temporal worker for the closer's task queue on the shared Temporal server
schedule       create (or update) the every-2-hours schedule
seen-running   start one closer run for a change the integration reader marked SEEN RUNNING (signal-with-start)
run-once       run the closer in this process, ticket by ticket, with the same handler (the one-time triage)
read           print a finished workflow run's per-ticket decision list, also of a run that ended as failed
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

if TYPE_CHECKING:
    from temporalio.client import Client

from omnimarket.handlers.operating_limits import LimitsUnreadError
from omnimarket.models.readings_owed import ModelReadingsOwedList
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelProofCloseRequest,
)
from omnimarket.models.temporal_run_bounds import (
    DEFAULT_EXECUTION_TIMEOUT,
    schedule_execution_timeout,
)
from omnimarket.models.ticket_closer import (
    ModelCloserCandidate,
    ModelCloserVerifyReading,
)
from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
    CloserRunVerdict,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)
from omnimarket.nodes.node_image_labels_read_effect.handlers.handler_image_labels_read import (
    HandlerImageLabelsRead,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_decision import (
    HandlerRunningBuildDecision,
    HandlerRunningBuildHolds,
    running_workloads,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_read import (
    HandlerRunningBuildRead,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_ticket_choice import (
    HandlerSprintCloserTicketChoice,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_ticket_list_read import (
    HandlerSprintCloserTicketListRead,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
    ProtocolTicketChoice,
    ProtocolTicketListRead,
    live_sources_from_env,
    readings_owed_held_reason,
    readings_owed_publication_error,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelSprintCloserPlan,
    ModelSprintCloserRunResult,
    readings_owed_of,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.handler_ticket_closer_scheduled import (
    HandlerTicketCloserScheduled,
)

CONTRACT = Path(__file__).with_name("contract.yaml")
# The workflow task slots of the worker, the SDK's own default.
WORKFLOW_SLOTS = 100
# What the closer is composed with to judge the running workloads (OMN-26906): the composing function, then the classes
# it is given. The decision class is registered in a container, where the holds handler asks for it.
RUNNING_WORKLOADS = (
    running_workloads,
    HandlerRunningBuildRead,
    HandlerImageLabelsRead,
    HandlerRunningBuildDecision,
    HandlerRunningBuildHolds,
)


class _ScheduledCloserProof(HandlerTicketCloserScheduled):
    """The scheduled closer, asked only for the receipt a clean verifier pass adds to a proof request."""

    def verifier_receipt(
        self, candidate: ModelCloserCandidate, reading: ModelCloserVerifyReading
    ) -> ModelProofCloseRequest | None:
        return self._runtime_proof(candidate, reading)


def live_sources(home_root: Path) -> LiveSprintCloserSources:
    """The closer as it runs: its live readers, with the closeout decision node asked before every Done."""
    decision_node = HandlerDodCloseoutSweep()
    container = ticket_list_container()
    return live_sources_from_env(
        home_root,
        closeout_node=decision_node,
        verifier_receipt=_ScheduledCloserProof().verifier_receipt,
        running=RUNNING_WORKLOADS,
        # The container answers by the protocol; its signature is typed by class.
        ticket_list=container.get_service(cast("type", ProtocolTicketListRead)),
        ticket_choice=container.get_service(cast("type", ProtocolTicketChoice)),
    )


def ticket_list_container() -> ModelONEXContainer:
    """The container that holds the handlers which read the hourly ticket list and choose from it."""
    container = ModelONEXContainer()
    for protocol, handler in (
        (ProtocolTicketListRead, HandlerSprintCloserTicketListRead()),
        (ProtocolTicketChoice, HandlerSprintCloserTicketChoice()),
    ):
        run_coro_sync(
            container.service_registry.register_instance(
                cast("type", protocol), handler
            )
        )
    return container


def load_config() -> dict[str, object]:
    data = cast(dict[str, object], yaml.safe_load(CONTRACT.read_text()))
    return cast(dict[str, object], data["sprint_closer"])


def build_plan(
    cfg: dict[str, object],
    *,
    dry_run: bool,
    trigger: str,
    actor: str | None,
    tickets: list[str] | None,
) -> ModelSprintCloserPlan:
    return ModelSprintCloserPlan(
        owner_assignees=tuple(
            n.strip()
            for n in os.environ.get(str(cfg["owner_assignees_env"]), "").split(",")
            if n.strip()
        ),
        actor=actor or str(cfg["actor"]),
        dry_run=dry_run,
        trigger=trigger,
        ticket_ids=tuple(tickets or ()),
        activity_timeout_seconds=int(cast(int, cfg["activity_timeout_seconds"])),
        activity_max_attempts=int(cast(int, cfg["activity_max_attempts"])),
    )


async def _client(target: str, namespace: str) -> Client:
    from temporalio.client import Client

    return await Client.connect(target, namespace=namespace)


async def run_worker(target: str, namespace: str, queue: str, home_root: Path) -> None:
    from temporalio.worker import FixedSizeSlotSupplier, Worker, WorkerTuner

    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_slots import (
        BatchWidthSlots,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
        SprintCloserActivities,
        SprintCloserWorkflow,
    )

    sources = live_sources(home_root)
    acts = SprintCloserActivities(sources, CloserRunVerdict())
    client = await _client(target, namespace)
    try:
        sources.start_run()
    except LimitsUnreadError as exc:
        # The worker still serves: each run reads the record itself and ends naming the unread keys.
        sys.stderr.write(f"{exc}\n")

    def width() -> int:
        # One slot until a run has read the record: the list activity needs one to read it.
        return 1 if sources.limits is None else sources.limits.batch_width

    # One slot per ticket of a batch: a ticket waiting for a slot spends its schedule-to-start limit.
    tuner = WorkerTuner.create_composite(
        workflow_supplier=FixedSizeSlotSupplier(WORKFLOW_SLOTS),
        activity_supplier=BatchWidthSlots(
            width, recheck_s=float(cast(float, load_config()["slot_recheck_seconds"]))
        ),
        local_activity_supplier=FixedSizeSlotSupplier(WORKFLOW_SLOTS),
        nexus_supplier=FixedSizeSlotSupplier(WORKFLOW_SLOTS),
    )
    # Threads are started as they are needed; the slot supplier bounds how many run.
    with ThreadPoolExecutor(max_workers=sys.maxsize) as pool:
        await Worker(
            client,
            task_queue=queue,
            workflows=[SprintCloserWorkflow],
            activities=[
                acts.list_tickets,
                acts.run_ticket,
                acts.run_verdict,
                acts.publish_readings_owed,
            ],
            activity_executor=pool,
            tuner=tuner,
        ).run()


async def create_schedule(
    target: str,
    namespace: str,
    queue: str,
    plan: ModelSprintCloserPlan,
    schedule_id: str,
    hours: int,
    first_in: timedelta | None = None,
) -> str:
    from temporalio.client import (
        Schedule,
        ScheduleActionStartWorkflow,
        ScheduleAlreadyRunningError,
        ScheduleIntervalSpec,
        ScheduleOverlapPolicy,
        SchedulePolicy,
        ScheduleSpec,
        ScheduleUpdate,
        ScheduleUpdateInput,
    )

    from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
        WORKFLOW_NAME,
    )

    every = timedelta(hours=hours)
    # fires are offset + k * every: an offset puts the first fire ``first_in`` from now, the cadence stays ``every``
    offset = (
        timedelta(
            seconds=int((datetime.now(UTC) + first_in).timestamp())
            % int(every.total_seconds())
        )
        if first_in is not None
        else timedelta(0)
    )
    client = await _client(target, namespace)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            WORKFLOW_NAME,
            plan.model_dump_json(),
            id=f"{schedule_id}-run",
            task_queue=queue,
            execution_timeout=schedule_execution_timeout(every),
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=every, offset=offset)]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
    )
    try:
        await client.create_schedule(schedule_id, schedule)
        return "created"
    except ScheduleAlreadyRunningError:

        def _update(_: ScheduleUpdateInput) -> ScheduleUpdate:
            return ScheduleUpdate(schedule=schedule)

        await client.get_schedule_handle(schedule_id).update(_update)
        return "updated"


async def start_seen_running(
    target: str, namespace: str, queue: str, plan: ModelSprintCloserPlan, change: str
) -> str:
    from temporalio.common import WorkflowIDReusePolicy

    from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
        SEEN_RUNNING_SIGNAL,
        WORKFLOW_NAME,
    )

    client = await _client(target, namespace)
    wf_id = f"sprint-closer-seen-running-{change}"
    await client.start_workflow(
        WORKFLOW_NAME,
        plan.model_dump_json(),
        id=wf_id,
        task_queue=queue,
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        execution_timeout=DEFAULT_EXECUTION_TIMEOUT,
        start_signal=SEEN_RUNNING_SIGNAL,
        start_signal_args=[change],
    )
    return wf_id


async def read_run(target: str, namespace: str, workflow_id: str) -> str:
    from temporalio.client import WorkflowFailureError
    from temporalio.exceptions import ApplicationError

    from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
        PLAN_REFUSED_TYPE,
        RUN_FAILED_TYPE,
    )

    client = await _client(target, namespace)
    try:
        return cast(str, await client.get_workflow_handle(workflow_id).result())
    except WorkflowFailureError as exc:
        cause = exc.cause
        if isinstance(cause, ApplicationError) and cause.type == RUN_FAILED_TYPE:
            return str(cause.details[0])
        if isinstance(cause, ApplicationError) and cause.type == PLAN_REFUSED_TYPE:
            return cause.message
        raise


def _home_root(ap: argparse.ArgumentParser, value: str | None) -> Path:
    if not value:
        ap.error("--omni-home or the OMNI_HOME environment variable is required")
    return Path(value)


def main(argv: list[str] | None = None) -> int:
    cfg = load_config()
    ap = argparse.ArgumentParser(prog="node_sprint_closer_effect")
    sub = ap.add_subparsers(dest="verb", required=True)
    for verb in ("worker", "schedule", "seen-running", "run-once", "read"):
        p = sub.add_parser(verb)
        p.add_argument(
            "--target-host",
            default=os.environ.get("ONEX_TEMPORAL_ADDRESS", str(cfg["target_host"])),
        )
        p.add_argument("--namespace", default="default")
        p.add_argument("--task-queue", default=str(cfg["task_queue"]))
        p.add_argument(
            "--omni-home", dest="home_root", default=os.environ.get("OMNI_HOME")
        )
        p.add_argument(
            "--live",
            action="store_true",
            help="write comments and states of the tickets the stored approval names (default: dry run)",
        )
        p.add_argument("--actor", default=None)
        p.add_argument("--ticket", action="append", default=None)
        p.add_argument("--change", default=None)
        p.add_argument("--workflow-id", default=None)
        p.add_argument(
            "--first-in-minutes",
            type=int,
            default=None,
            help="schedule: put the first fire this many minutes from now (the cadence is unchanged)",
        )
        p.add_argument(
            "--journal",
            default=None,
            help="run-once: append one JSON line per ticket here",
        )
    args = ap.parse_args(argv)
    queue, target = args.task_queue, args.target_host
    if args.verb == "worker":
        asyncio.run(
            run_worker(target, args.namespace, queue, _home_root(ap, args.home_root))
        )
        return 0
    if args.verb == "read":
        sys.stdout.write(
            asyncio.run(read_run(target, args.namespace, args.workflow_id)) + "\n"
        )
        return 0
    trigger = {
        "schedule": "schedule",
        "seen-running": f"seen_running:{args.change}",
    }.get(args.verb, "manual")
    plan = build_plan(
        cfg,
        dry_run=not args.live,
        trigger=trigger,
        actor=args.actor,
        tickets=args.ticket,
    )
    if args.verb == "schedule":
        sys.stdout.write(
            asyncio.run(
                create_schedule(
                    target,
                    args.namespace,
                    queue,
                    plan,
                    str(cfg["schedule_id"]),
                    int(cast(int, cfg["interval_hours"])),
                    timedelta(minutes=args.first_in_minutes)
                    if args.first_in_minutes is not None
                    else None,
                )
            )
            + "\n"
        )
        return 0
    if args.verb == "seen-running":
        if not args.change:
            ap.error("seen-running needs --change <repo>#<n>")
        sys.stdout.write(
            asyncio.run(
                start_seen_running(target, args.namespace, queue, plan, args.change)
            )
            + "\n"
        )
        return 0
    sources = live_sources(_home_root(ap, args.home_root))
    try:
        plan = plan.model_copy(update={"limits": sources.start_run(own_reader=True)})
    except LimitsUnreadError as exc:
        # No ticket has been read, commented on or changed.
        sys.stderr.write(f"{exc}\n")
        return 1
    outcomes = []
    failed: list[str] = []
    selection = sources.list_tickets(plan)
    for tid in selection.ticket_ids:
        try:
            outcome = sources.run_ticket(plan, tid)
        except (
            Exception
        ) as exc:  # one ticket's failure is reported, the others still run
            sys.stderr.write(
                json.dumps({"ticket_id": tid, "error": str(exc)[:500]}) + "\n"
            )
            failed.append(tid)
            continue
        outcomes.append(outcome)
        line = outcome.model_dump_json()
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        if args.journal:
            with open(args.journal, "a") as fh:
                fh.write(line + "\n")
    listing = ModelReadingsOwedList(
        run_id="run-once",
        finished_at=datetime.now(UTC),
        trigger="manual",
        readings_owed=readings_owed_of(outcomes),
    )
    not_sent = readings_owed_held_reason(plan.dry_run)
    if selection.list_unread:
        # An empty list of owed readings would replace the last one a run that read tickets sent.
        not_sent = "the ticket list was not read"
    publish_error = (
        None if not_sent else readings_owed_publication_error(sources, listing)
    )
    sys.stderr.write(
        ModelSprintCloserRunResult(
            workflow_id="run-once",
            trigger="manual",
            outcomes=tuple(outcomes),
            listed=selection.listed,
            left_out=selection.left_out,
            list_read_at=selection.list_read_at,
            list_unread=selection.list_unread,
            readings_owed=listing.readings_owed,
            readings_owed_publish_error=publish_error,
            readings_owed_not_sent_reason=not_sent,
        ).model_dump_json()
        + "\n"
    )
    # a ticket whose close attempt raised or that was not read stays open: the run says so in its exit code
    # an unread list read no ticket, which is a failed run too
    unread = selection.list_unread or any(o.unread_reason for o in outcomes)
    return 1 if failed or unread else 0
