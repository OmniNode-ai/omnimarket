# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI of the lab fill workflow node.

worker      run the Temporal worker for the lab fill task queue
schedule    create (or update) the recurring lab fill schedule; ``--retire`` deletes the schedule its ``--source`` names instead (``--source lane-queue``: the shared lane queue's)
read        print a finished workflow run's result
queue-*     the lane queue fill's steps and its queue (runtime_lane_queue_fill)
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast

import yaml

if TYPE_CHECKING:
    from temporalio.client import Client

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_lab_fill_run import (
    HandlerLabFillRun,
    StepRunner,
    run_step,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_step_admission import (
    queue_argv,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
    ModelLabFillRunResult,
    ModelLabFillTemporalPlan,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    schedule_execution_timeout,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    VERBS as QUEUE_VERBS,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    add_arguments,
    load_queue_config,
    run_verb,
)

CONTRACT = Path(__file__).with_name("contract.yaml")
TICK_MODULE = "omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick"
THIS_MODULE = "omnimarket.nodes.node_lab_fill_temporal_effect"


def load_config() -> dict[str, object]:
    data = cast(dict[str, object], yaml.safe_load(CONTRACT.read_text()))
    return cast(dict[str, object], data["lab_fill_temporal"])


def build_plan(
    cfg: dict[str, object],
    *,
    task_queue: str,
    python: str,
    registry_root: str,
    overlay_roots: str,
) -> ModelLabFillTemporalPlan:
    if not overlay_roots:
        raise ValueError(
            "the lab fill steps need the overlay roots the host's lab-fill tick unit carries "
            "(ONEX_SKILL_OVERLAY_ROOTS): without them the tick loads work sources the host does not hold"
        )
    uv = shutil.which("uv")
    if uv is None:
        raise ValueError(
            "the lab fill steps run `uv`, and the scheduling host has none on PATH"
        )
    return ModelLabFillTemporalPlan(
        task_queue=task_queue,
        plan_argv=(python, "-m", TICK_MODULE, "--plan"),
        # The whole pass, not the tick entry on the planned request: the request names the live work rows, which only the
        # process that read them holds, so a second process opened that name as a file and placed nothing (OMN-19998).
        launch_argv=(python, "-m", TICK_MODULE),
        max_attempts=int(cast(int, cfg["max_attempts"])),
        retry_initial_seconds=int(cast(int, cfg["retry_initial_seconds"])),
        activity_timeout_seconds=int(cast(int, cfg["activity_timeout_seconds"])),
        step_env={
            key: str(value).format(
                registry_root=registry_root,
                overlay_roots=overlay_roots,
                uv_dir=str(Path(uv).parent),
                python=python,
                activity_timeout_seconds=cfg["activity_timeout_seconds"],
            )
            for key, value in cast(dict[str, object], cfg["step_environment"]).items()
        },
    )


def build_queue_plan(
    cfg: dict[str, object],
    *,
    task_queue: str,
    python: str,
    registry_root: str,
    overlay_roots: str,
) -> ModelLabFillTemporalPlan:
    """The lane queue fill: the same two-step workflow, its steps the queue verbs."""
    base = build_plan(
        cfg,
        task_queue=task_queue,
        python=python,
        registry_root=registry_root,
        overlay_roots=overlay_roots,
    )
    plan_argv, launch_argv = queue_argv(python, THIS_MODULE, registry_root)
    queue_cfg = load_queue_config(registry_root)
    return base.model_copy(
        update={
            "plan_argv": tuple(plan_argv),
            "launch_argv": tuple(launch_argv),
            "activity_timeout_seconds": int(queue_cfg["activity_timeout_seconds"]),
            "retry_initial_seconds": int(queue_cfg["retry_initial_seconds"]),
        }
    )


def run_once(
    cfg: dict[str, object],
    *,
    registry_root: str,
    overlay_roots: str,
    runner: StepRunner = run_step,
) -> ModelLabFillRunResult:
    plan = build_plan(
        cfg,
        task_queue=str(cfg["task_queue"]),
        python=sys.executable,
        registry_root=registry_root,
        overlay_roots=overlay_roots,
    )
    return HandlerLabFillRun(runner=runner).handle(plan)


async def _client(target: str, namespace: str) -> Client:
    from temporalio.client import Client

    return await Client.connect(target, namespace=namespace)


async def run_worker(target: str, namespace: str, queue: str) -> None:
    from temporalio.worker import Worker

    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.temporal_lab_fill import (
        LabFillWorkflow,
        lab_fill_step,
    )

    client = await _client(target, namespace)
    await Worker(
        client,
        task_queue=queue,
        workflows=[LabFillWorkflow],
        activities=[lab_fill_step],
    ).run()


async def create_schedule(
    target: str,
    namespace: str,
    queue: str,
    plan: ModelLabFillTemporalPlan,
    schedule_id: str,
    every: timedelta,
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

    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.temporal_lab_fill import (
        WORKFLOW_NAME,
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
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=every)]),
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


async def retire_schedule(target: str, namespace: str, schedule_id: str) -> str:
    """Delete the named schedule: ``retired``, or ``absent`` when the server holds none by that id.

    A schedule is retired through the verb that creates it, so a duplicate sender of the lane queue goes through the same
    door as the one that made it. The worker and every other schedule on the task queue are untouched.
    """
    from temporalio.service import RPCError, RPCStatusCode

    client = await _client(target, namespace)
    try:
        await client.get_schedule_handle(schedule_id).delete()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            return "absent"
        raise
    return "retired"


async def read_run(target: str, namespace: str, workflow_id: str) -> str:
    client = await _client(target, namespace)
    return cast(str, await client.get_workflow_handle(workflow_id).result())


def main(argv: list[str] | None = None) -> int:
    cfg = load_config()
    ap = argparse.ArgumentParser(prog="node_lab_fill_temporal_effect")
    sub = ap.add_subparsers(dest="verb", required=True)
    for verb in ("worker", "schedule", "read", "run"):
        p = sub.add_parser(verb)
        p.add_argument("--target-host", default=str(cfg["target_host"]))
        p.add_argument("--namespace", default="default")
        p.add_argument("--task-queue", default=str(cfg["task_queue"]))
        p.add_argument("--workflow-id", default=None)
        p.add_argument("--registry-root", default="")
        p.add_argument("--overlay-roots", default="")
        p.add_argument(
            "--source", choices=("lab-fill", "lane-queue"), default="lab-fill"
        )
        p.add_argument(
            "--retire",
            action="store_true",
            help="schedule only: delete the schedule --source names instead of creating it",
        )
    for verb in QUEUE_VERBS:
        add_arguments(sub.add_parser(verb), verb)
    args = ap.parse_args(argv)
    if args.verb in QUEUE_VERBS:
        return run_verb(args)
    if args.verb == "run":
        if not args.registry_root:
            ap.error("run needs --registry-root")
        if not args.overlay_roots:
            ap.error("run needs --overlay-roots")
        result = run_once(
            cfg, registry_root=args.registry_root, overlay_roots=args.overlay_roots
        )
        sys.stdout.write(result.launch_output + "\n")
        return 0
    if args.verb == "worker":
        asyncio.run(run_worker(args.target_host, args.namespace, args.task_queue))
        return 0
    if args.verb == "read":
        sys.stdout.write(
            asyncio.run(read_run(args.target_host, args.namespace, args.workflow_id))
            + "\n"
        )
        return 0
    if not args.registry_root:
        ap.error("schedule needs --registry-root")
    queued = args.source == "lane-queue"
    if args.retire:
        named = load_queue_config(args.registry_root) if queued else cfg
        schedule_id = str(named["schedule_id"])
        outcome = asyncio.run(
            retire_schedule(args.target_host, args.namespace, schedule_id)
        )
        sys.stdout.write(f"{outcome} {schedule_id}\n")
        return 0
    if not args.overlay_roots:
        ap.error("schedule needs --overlay-roots")
    recurrence = load_queue_config(args.registry_root) if queued else cfg
    plan = (build_queue_plan if queued else build_plan)(
        cfg,
        task_queue=args.task_queue,
        python=sys.executable,
        registry_root=args.registry_root,
        overlay_roots=args.overlay_roots,
    )
    sys.stdout.write(
        asyncio.run(
            create_schedule(
                args.target_host,
                args.namespace,
                args.task_queue,
                plan,
                str(recurrence["schedule_id"]),
                timedelta(seconds=int(cast(int, recurrence["interval_seconds"]))),
            )
        )
        + "\n"
    )
    return 0
