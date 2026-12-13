# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI of the lab fill workflow node.

worker      run the Temporal worker for the lab fill task queue
schedule    create (or update) the recurring lab fill schedule
read        print a finished workflow run's result
"""

from __future__ import annotations

import argparse
import asyncio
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
from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
    ModelLabFillRunResult,
    ModelLabFillTemporalPlan,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    schedule_execution_timeout,
)

CONTRACT = Path(__file__).with_name("contract.yaml")
TICK_MODULE = "omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick"
LAUNCH_MODULE = "omnimarket.nodes.node_lab_fill_effect.tick_entry"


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
    return ModelLabFillTemporalPlan(
        task_queue=task_queue,
        plan_argv=(python, "-m", TICK_MODULE, "--plan"),
        launch_argv=(python, "-m", LAUNCH_MODULE),
        max_attempts=int(cast(int, cfg["max_attempts"])),
        retry_initial_seconds=int(cast(int, cfg["retry_initial_seconds"])),
        activity_timeout_seconds=int(cast(int, cfg["activity_timeout_seconds"])),
        step_env={
            key: str(value).format(
                registry_root=registry_root, overlay_roots=overlay_roots
            )
            for key, value in cast(dict[str, object], cfg["step_environment"]).items()
        },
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
    args = ap.parse_args(argv)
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
    if not args.overlay_roots:
        ap.error("schedule needs --overlay-roots")
    plan = build_plan(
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
                str(cfg["schedule_id"]),
                timedelta(seconds=int(cast(int, cfg["interval_seconds"]))),
            )
        )
        + "\n"
    )
    return 0
