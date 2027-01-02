# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill-tick CronJob's entry: one pass of the lane queue fill (OMN-28003).

    python -m omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick \\
        --state-dir <dir> --plans-today-dir <dir> --min-lanes 30 --max-lanes 40 [--dry-run]

Reads the lines from the declared lane queue (the lab fill's shared store), the running lanes from the ledger's bus
read and the placement settings from the queue's own store; places each leased line through the settings' runner.
Prints one FILL line, or ``FILL REFUSED <kind>: <detail>`` when it sent nothing. ``--dry-run`` reads the settings, the running
lanes, this host's runner and the runner's secrets, then prints ``FILL DRY-RUN ...`` with the room a real pass would take: no
line is leased and nothing is placed, so a pod proves its inputs without sending a lane.

A pass under the floor with nothing queued stores lines derived from the ticket snapshot, and a count under the floor for
two passes raises one delivered alarm, as a host that takes no lane while lines wait does (``--dry-run`` does none of it).

Exit 0: the pass ran. Exit 65: the queue refused the pass's own lines. Exit 69: an input was unavailable and no line was
leased. Exit 78: the arguments or a directory are wrong. The result of every pass is written to ``last-run.json`` under
``--state-dir``.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast

from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync
from pydantic import ValidationError

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.lane_settlement import (
    ModelLaneHost,
    ModelLaneHosts,
)
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.nodes.node_floor_fill_orchestrator import runtime_floor_fill_work_queue
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    END_MARK,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver_route import (
    HandlerLabAlarmDeliverRoute,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    AlreadyMet,
    ModelLaneQueueBounds,
    ModelLaneQueueLaunch,
    ModelLaneQueuePlan,
    ModelLaneQueueSettings,
    launch_tick,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    pass_umbrella_tickets,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
    LedgerRowBatch,
    ModelLaneRows,
    already_met_reader,
    empty_endings_reader,
    lane_rows,
    load_queue_config,
    load_second_reader_lines,
    placement_settings,
    plan_lines,
    runner_placer,
    store_secrets,
    with_store_limits,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_placement import (
    HostTableError,
    load_host_table,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place import (
    HandlerLabPoolPlace,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_fill_lane_plan import (
    HandlerFillLanePlan,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_floor_backfill import (
    HandlerFloorBackfill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_host_idle import (
    HandlerHostIdle,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_lane_fill_tick import (
    RUNNER_ABSENT_PREFIX,
    HandlerLaneFillTick,
    reader_loader,
    stored_lines,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_open_change_backfill import (
    HandlerOpenChangeBackfill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_waiting_report import (
    HandlerWaitingReport,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    EnumLaneFillRefusal,
    ModelLaneFillTickRequest,
    ModelLaneFillTickResult,
    ModelPassBudget,
    ModelPreviousPass,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
    ProtocolFloorKeeper,
    ProtocolLaneLauncher,
    ProtocolLaneRowsReader,
    ProtocolLaneSettler,
    ProtocolPlacerFactory,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_backfill import (
    Deliver,
    floor_keeper,
    log_step,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_history import (
    JobHistoryReader,
    ledger_history_reader,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_process import (
    STEP_FILE,
    FloorStepClock,
    floor_process_settings,
    isolated_floor_keeper,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_host_idle import host_watch
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_lane_runs import (
    lane_settler,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_open_change_backfill import (
    open_change_step,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_pass_memory import (
    pass_memory_settings,
    runners_that_fit,
    stage_writer,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_place_runner import (
    RunnerPlacementError,
    served_runner,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_waiting_report import (
    WaitingReport,
)
from omnimarket.nodes.node_lane_settlement_compute.handlers.handler_lane_settlement import (
    HandlerLaneSettlement,
)
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from omnimarket.nodes.node_red_answer_compute import NodeRedAnswerCompute
from omnimarket.nodes.node_unworked_repair_line_compute.handlers.handler_unworked_repair_line import (
    HandlerUnworkedRepairLine,
)
from omnimarket.protocols.protocol_red_answer import RED_ANSWER

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

LAST_RUN_FILE = "last-run.json"
#: The queue-store document of the last pass that could place; it starts with ``@``, which no lane name does.
PREVIOUS_PASS_KEY = "@fill-tick/previous-pass"
EXIT_LINE_REFUSED = 65
EXIT_INPUT_UNAVAILABLE = 69
EXIT_BAD_CONFIGURATION = 78
_EXIT = {
    EnumLaneFillRefusal.BAD_BOUNDS: EXIT_BAD_CONFIGURATION,
    EnumLaneFillRefusal.DIRECTORY_MISSING: EXIT_BAD_CONFIGURATION,
    EnumLaneFillRefusal.LINE_REFUSED: EXIT_LINE_REFUSED,
}


def exit_code(result: ModelLaneFillTickResult) -> int:
    """0 for a pass that ran; a refusal's own code otherwise (anything not listed is an unavailable input)."""
    if result.refusal is None:
        return 0
    return _EXIT.get(result.refusal.kind, EXIT_INPUT_UNAVAILABLE)


def _refusal_result(
    min_lanes: int, kind: EnumLaneFillRefusal, detail: str, *, dry_run: bool
) -> ModelLaneFillTickResult:
    """A refusal of ``main``, which has no ceiling in force to report."""
    return ModelLaneFillTickResult.refused_pass(
        kind, detail, dry_run=dry_run, min_lanes=max(0, min_lanes), ceiling=None
    )


def _write_last_run(
    state_dir: Path, result: ModelLaneFillTickResult, at: datetime
) -> None:
    """Keep the pass's reading beside the state, so a pod that ended is read from the claim and not its log."""
    body = json.dumps(
        {
            "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "result": result.model_dump(mode="json"),
        }
    )
    target = state_dir / LAST_RUN_FILE
    scratch = state_dir / f".{LAST_RUN_FILE}.tmp"
    scratch.write_text(body + "\n", encoding="utf-8")
    scratch.replace(target)


class _ReadOnlyWindowCache:
    """The queue's kept slot digests for a dry pass: read where one is stored, never written."""

    def __init__(self, queue: HandlerFloorFillWorkQueue) -> None:
        self._queue = queue

    def document(self, item: str) -> str | None:
        return self._queue.document(item)

    def put_document(self, item: str, text: str) -> None:
        return None


def lane_reader(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    *,
    dry_run: bool,
) -> ProtocolLaneRowsReader:
    """The running lanes of the lookback, read over the bus; the digest of each sealed slot is kept in the queue's store.

    A dry run reads the kept digests and keeps none.
    """
    cache = _ReadOnlyWindowCache(queue) if dry_run else queue

    def read(since: datetime, until: datetime, /) -> ModelLaneRows:
        return lane_rows(config["lane_rows"], since, until, env, cache=cache)

    return read


def pod_placement_config(
    config: Mapping[str, Any], scratch_dir: Path | None = None
) -> dict[str, Any]:
    """The queue's config as a pod places with it: no systemd scope, and scratch on the registry volume when one is named.

    The runner links the ledger's archive into its scratch directory, and a link cannot cross a volume: the queue's own scratch
    sits under the state directory (a claim volume), the archive under the registry volume. ``scratch_dir`` moves the placement's
    ``TMPDIR`` onto the registry volume; the task and answer files stay in the state directory, where a ended pod is read from.
    """
    placed: dict[str, Any] = {**config, "launch_prefix": []}
    if scratch_dir is not None:
        scratch_dir.mkdir(parents=True, exist_ok=True)
        placed["place_environment"] = {
            **config["place_environment"],
            "TMPDIR": str(scratch_dir),
        }
    return placed


def placer_factory(
    config: Mapping[str, Any],
    env: Mapping[str, str],
    mount_roots: Sequence[PurePosixPath] = (),
    plugins_dir: PurePosixPath | None = None,
    scratch_dir: Path | None = None,
) -> ProtocolPlacerFactory:
    """The runner's placer for these settings; the runner must be on this host, and the secrets come by reference.

    The runner is served where ``served_runner`` puts the stored path: a pod rebases a row in a host's plugin directory
    onto its own (``--plugins-dir``), the same way its prepare step placed it.
    """

    def make(settings: ModelLaneQueueSettings, /) -> Placer:
        try:
            served = str(served_runner(settings.runner, mount_roots, plugins_dir))
        except RunnerPlacementError as exc:
            raise LaneQueueInputError(f"{RUNNER_ABSENT_PREFIX} {exc}") from exc
        if not Path(served).is_file():
            raise LaneQueueInputError(
                f"{RUNNER_ABSENT_PREFIX} {served} is not on this host, so no line can be placed here"
            )
        settings = settings.model_copy(update={"runner": served})
        secrets = store_secrets(config, settings)
        # The pod is the supervisor: the systemd scope the lab hosts wrap a placement in does not exist here.
        return runner_placer(
            pod_placement_config(config, scratch_dir), settings, {**env, **secrets}
        )

    return make


def carry_umbrella_tickets(
    queue: HandlerFloorFillWorkQueue, keep: ProtocolFloorKeeper
) -> ProtocolFloorKeeper:
    """``keep`` with the pass's umbrella ticket set on its reading, so the floor step's process reads none (OMN-28116)."""

    def kept(reading: ModelFloorBackfillRequest, /) -> ModelFloorBackfillResult:
        return keep(
            reading.model_copy(update={"umbrella_tickets": queue.umbrella_tickets})
        )

    return kept


def read_first_reader(
    config: Mapping[str, Any], env: Mapping[str, str], now: Callable[[], datetime]
) -> AlreadyMet | None:
    """The queue's read-first reading as this pass takes it (OMN-28209).

    This pass's own config is rooted at its state directory, which holds no clone and no interpreter. The reading alone is
    rooted at ``OMNI_HOME``, the folder that holds the clones, and runs the lab command under the running interpreter.
    """
    registry_root = env.get("OMNI_HOME", "").strip()
    if not registry_root:
        sys.stderr.write("lane-queue READ-FIRST-OFF: OMNI_HOME is not set\n")
        return None
    declared = load_queue_config(registry_root)["read_first"]
    _declared_interpreter, *words = shlex.split(str(declared["command"]))
    command = shlex.join([sys.executable, *words])
    return already_met_reader(
        {**config, "read_first": {**declared, "command": command}},
        env,
        now,
        registry_root,
    )


def lane_launcher(
    config: Mapping[str, Any],
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    last_start: datetime,
    report: WaitingReport,
    batch: LedgerRowBatch,
) -> ProtocolLaneLauncher:
    bounds = ModelLaneQueueBounds.model_validate(config["bounds"])

    def launch(
        plan: ModelLaneQueuePlan, place: Placer, fill: int, limit: int, /
    ) -> ModelLaneQueueLaunch:
        return launch_tick(
            plan,
            queue,
            place,
            bounds,
            start_by=last_start,
            now=now,
            on_refused=report.closing(batch.refused()),
            fill=fill,
            limit=limit,
            already_met=read_first_reader(config, env, now) if plan.take else None,
            empty_endings=empty_endings_reader(config, env, now, queue)
            if plan.take
            else None,
        )

    return launch


def p0_waiting(queue: HandlerFloorFillWorkQueue) -> tuple[str, ...]:
    """The P0 lines waiting, for a pass that refused; a store that cannot be read is named on stderr instead."""
    try:
        return tuple(lane for lane in queue.pending() if queue.is_p0(lane))
    except (
        Exception
    ) as exc:  # the pass is already refusing; its own refusal must still be printed
        sys.stderr.write(f"lane-queue P0-UNREAD {type(exc).__name__}: {exc}\n")
        return ()


def previous_pass(queue: HandlerFloorFillWorkQueue) -> ModelPreviousPass | None:
    """The stored mark, an empty one when none is stored. None for one that cannot be read: it is named on stderr, the
    pass fills to the floor alone and writes over it only once it has placed."""
    try:
        text = queue.document(PREVIOUS_PASS_KEY)
        return ModelPreviousPass.model_validate_json(text or "{}")
    except (ValueError, OSError, RuntimeError, NodeOverlayError) as exc:
        sys.stderr.write(
            f"fill-tick PREVIOUS-PASS-UNREAD {type(exc).__name__}: {exc}\n"
        )
        return None


def keep_pass(queue: HandlerFloorFillWorkQueue, mark: ModelPreviousPass) -> None:
    """Store the mark; a store that refuses is named on stderr, since the lines are already placed."""
    try:
        queue.put_document(PREVIOUS_PASS_KEY, mark.model_dump_json())
    except (ValueError, OSError, RuntimeError, NodeOverlayError) as exc:
        sys.stderr.write(
            f"fill-tick PREVIOUS-PASS-UNKEPT {type(exc).__name__}: {exc}\n"
        )


def lane_hosts(env: Mapping[str, str]) -> ModelLaneHosts:
    """The hosts of the lab host table that can hold a lane; a row out of placement, or this host's own, is not asked."""
    try:
        table = load_host_table(env)
    except HostTableError as exc:
        raise LaneQueueInputError(f"lane-runs: {exc}") from exc
    return ModelLaneHosts(
        hosts=tuple(
            ModelLaneHost(name=row.name, targets=(row.target, *row.fallback_targets))
            for row in table.hosts
            if row.available and not row.local
        ),
        roots=tuple(table.registry_root_candidates or ()),
    )


def pass_started(stamp: Path | None, now: datetime) -> datetime:
    """When the job started: the epoch seconds the prepare step wrote to ``stamp``; with no stamp named, now.

    The CronJob's deadline counts from the job's start, and the prepare step runs before this process does.
    """
    if stamp is None:
        return now
    try:
        return datetime.fromtimestamp(int(stamp.read_text(encoding="utf-8")), UTC)
    except (OSError, ValueError) as exc:
        raise ValueError(f"--started-at-file {stamp}: {exc}") from exc


def main(
    argv: Sequence[str] | None = None,
    *,
    store: ProtocolFloorStateStore | None = None,
    environ: Mapping[str, str] | None = None,
    read_lanes: ProtocolLaneRowsReader | None = None,
    settle_lanes: ProtocolLaneSettler | None = None,
    make_placer: ProtocolPlacerFactory | None = None,
    now: Callable[[], datetime] | None = None,
    deliver_alarm: Deliver | None = None,
    read_hosts: Callable[[], ModelLaneHosts] | None = None,
    floor_command: Sequence[str] | None = None,
    limits_store: ProtocolOverlayStore | None = None,
    read_job_history: JobHistoryReader | None = None,
    read_notices: JobHistoryReader | None = None,
    read_advertisements: Callable[[], Sequence[ModelHostCapacityAdvertisement]]
    | None = None,
    place_judge: HandlerLabPoolPlace | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="node_lane_fill_tick_effect", description=__doc__
    )
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--plans-today-dir", required=True)
    parser.add_argument("--min-lanes", required=True, type=int)
    parser.add_argument("--max-lanes", required=True, type=int)
    parser.add_argument(
        "--mount-root",
        action="append",
        default=[],
        help="a directory the pod mounts for the runner: a stored runner path under it is used as it is",
    )
    parser.add_argument(
        "--plugins-dir",
        type=PurePosixPath,
        default=None,
        help="the pod's own plugin directory: a stored runner path in a host's .claude/plugins is served from here",
    )
    parser.add_argument(
        "--scratch-dir",
        type=Path,
        default=None,
        help="a directory on the registry volume for each placement's scratch: the runner links the ledger archive into it",
    )
    parser.add_argument(
        "--started-at-file",
        type=Path,
        default=None,
        help="the epoch seconds the job started, written by the prepare step: the pass's deadline counts from it",
    )
    parser.add_argument(
        "--wait-until-file",
        type=Path,
        default=None,
        help="written with the epoch seconds at which the pod stops waiting on the runners it detached, inside the deadline",
    )
    parser.add_argument(
        "--snapshot-dir",
        action="append",
        type=Path,
        default=[],
        help="a directory holding linear-<date>.json, read when nothing is queued (default: --plans-today-dir)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="read the settings, the running lanes, the runner and the secrets, then stop: nothing is leased or placed",
    )
    # Set only on the child process that runs the floor step (``runtime_floor_process``).
    parser.add_argument("--floor-reading", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--floor-result", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--floor-ends", type=int, help=argparse.SUPPRESS)
    given = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(given)
    clock = now or (lambda: datetime.now(UTC))
    env = dict(process_environment() if environ is None else environ)

    def finish(result: ModelLaneFillTickResult, state_dir: Path | None) -> int:
        sys.stdout.write(result.tick_line() + "\n")
        if state_dir is not None and state_dir.is_dir():
            _write_last_run(state_dir, result, clock())
        return exit_code(result)

    state_dir = Path(args.state_dir)
    for name, directory in (
        ("--state-dir", state_dir),
        ("--plans-today-dir", Path(args.plans_today_dir)),
    ):
        if not directory.is_dir():
            return finish(
                _refusal_result(
                    args.min_lanes,
                    EnumLaneFillRefusal.DIRECTORY_MISSING,
                    f"{name} {directory} is not a directory",
                    dry_run=args.dry_run,
                ),
                None,
            )
    budget = ModelPassBudget.model_validate(
        load_packaged_contract_section("node_lane_fill_tick_effect", "pass_budget")
    )

    def bad_bounds(detail: str) -> int:
        return finish(
            _refusal_result(
                args.min_lanes,
                EnumLaneFillRefusal.BAD_BOUNDS,
                detail,
                dry_run=args.dry_run,
            ),
            state_dir,
        )

    try:
        request = ModelLaneFillTickRequest(
            min_lanes=args.min_lanes,
            max_lanes=args.max_lanes,
            run_seconds=budget.deadline_s,
            dry_run=args.dry_run,
        )
        started = pass_started(args.started_at_file, clock())
    except ValidationError as exc:
        return bad_bounds(exc.errors()[0]["msg"])
    except ValueError as exc:
        return bad_bounds(str(exc))
    last_start = started + timedelta(seconds=budget.last_start_s)
    # The pass's work ends here, the margin before the job's deadline.
    ends = started + timedelta(seconds=budget.deadline_s - budget.margin_s)
    # The floor step ends earlier still: the closing lines, alarms and report follow it.
    floor_ends = ends - timedelta(seconds=budget.closing_s)
    if args.wait_until_file is not None:
        # A runner follows its lane until the lane ends, far past this job: the pod waits for them only this long, so the
        # job ends complete instead of being killed at its deadline.
        args.wait_until_file.write_text(f"{int(ends.timestamp())}\n", encoding="utf-8")

    config = load_queue_config(str(state_dir))
    hosts = read_hosts or (lambda: lane_hosts(env))
    # The pod declares no state root, so the delivery keeps its state under the pass's own directory (OMN-28116).
    deliver = deliver_alarm or HandlerLabAlarmDeliverRoute(state_root=state_dir).handle
    placer_id = f"fill-tick-{clock():%Y-%m-%dT%H:%M:%SZ}"
    report: WaitingReport | None = None

    def keeper(
        queue: HandlerFloorFillWorkQueue,
        until: datetime,
        step: Callable[[str], None] = log_step,
    ) -> ProtocolFloorKeeper:
        snapshot_dirs = tuple(args.snapshot_dir) or (Path(args.plans_today_dir),)
        red_answers = ModelONEXContainer()
        run_coro_sync(
            red_answers.service_registry.register_instance(
                RED_ANSWER, NodeRedAnswerCompute()
            )
        )
        return floor_keeper(
            queue,
            env,
            clock,
            state_dir,
            snapshot_dirs,
            deliver,
            decision=HandlerFloorBackfill(),
            backfill=HandlerQueueBackfill(),
            ends=until,
            step=step,
            open_changes_step=open_change_step(
                queue,
                env,
                clock,
                snapshot_dirs,
                HandlerOpenChangeBackfill(red_answers),
                HandlerUnworkedRepairLine(red_answers),
                read_notices or ledger_history_reader(config, env, kinds=("MSG",)),
            ),
            job_history=read_job_history or ledger_history_reader(config, env),
        )

    queue: Any = None  # open_queue binds it in whichever branch runs

    def open_queue() -> None:
        """Bind the pass's queue, on the store it was handed or else on the live one."""
        nonlocal queue
        queue = HandlerFloorFillWorkQueue(
            store=runtime_floor_fill_work_queue.live_store(env)
            if store is None
            else store,
            now=clock,
            lease_ttl_seconds=int(config["lease_ttl_seconds"]),
        )

    if args.floor_reading is not None:
        open_queue()
        reading = ModelFloorBackfillRequest.model_validate_json(
            args.floor_reading.read_text(encoding="utf-8")
        )
        queue.umbrella_tickets = reading.umbrella_tickets
        steps = FloorStepClock(args.floor_result.with_name(STEP_FILE), clock)
        kept = keeper(queue, datetime.fromtimestamp(args.floor_ends, UTC), steps)(
            reading
        )
        steps.close()
        args.floor_result.write_text(kept.model_dump_json(), encoding="utf-8")
        return 0
    # With a store of its own the pass runs the floor step as a child process; an injected store cannot cross one.
    if floor_command is None and store is None:
        floor_command = (
            sys.executable,
            "-m",
            "omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick",
            *given,
        )
    try:
        open_queue()
        # Read both the queue and resident runner limits before leasing any work.
        config = with_store_limits(config, env, limits_store)
        memory = pass_memory_settings(limits_store)
        batch = LedgerRowBatch(config, env, clock)
        report = WaitingReport(
            queue,
            config,
            env,
            clock,
            started,
            int(
                cast(
                    "Mapping[str, int]",
                    load_packaged_contract_section(
                        "node_lane_fill_tick_effect", "waiting_report"
                    ),
                )["p0_after_s"]
            ),
            decision=HandlerWaitingReport(),
            dry_run=request.dry_run,
        )
        # Read once, before a line is leased; a later read the store does not answer cannot end the pass (OMN-28116).
        queue.umbrella_tickets = pass_umbrella_tickets()
        handler = HandlerLaneFillTick(
            read_settings=lambda: placement_settings(queue),
            read_lanes=read_lanes
            or lane_reader(config, queue, env, dry_run=request.dry_run),
            settle_lanes=settle_lanes
            or lane_settler(
                config,
                load_packaged_contract_section(
                    "node_lane_fill_tick_effect", "lane_runs"
                ),
                env,
                clock,
                read_hosts=hosts,
                handler=HandlerLaneSettlement(),
                dry_run=args.dry_run,
            ),
            make_placer=report.timing(
                make_placer
                or placer_factory(
                    config,
                    env,
                    [PurePosixPath(m) for m in args.mount_root],
                    args.plugins_dir,
                    args.scratch_dir,
                )
            ),
            plan=HandlerFillLanePlan(
                config=config,
                queue=queue,
                plan_lines=partial(plan_lines, queue),
                judge=place_judge
                or HandlerLabPoolPlace(
                    environ=env, table_source=partial(load_host_table, env)
                ),
                table_source=partial(load_host_table, env),
                end_mark=END_MARK,
                environ=env,
                now=clock,
                placer_id=placer_id,
                report=report,
                batch=batch,
                hold_until=ends,
                read_advertisements=read_advertisements,
            ),
            launch=lane_launcher(config, queue, env, clock, last_start, report, batch),
            now=clock(),
            lookback_seconds=ModelLaneQueueBounds.model_validate(
                config["bounds"]
            ).claim_lookback_seconds,
            clock=clock,
            last_start=last_start,
            keep_floor=carry_umbrella_tickets(
                queue,
                host_watch(
                    keeper(queue, floor_ends)
                    if floor_command is None
                    else isolated_floor_keeper(
                        floor_command,
                        floor_process_settings(),
                        state_dir,
                        env,
                        clock,
                        floor_ends,
                        fallback=keeper(queue, floor_ends),
                    ),
                    hosts,
                    clock,
                    state_dir,
                    deliver,
                    decision=HandlerHostIdle(),
                ),
            ),
            wave_size=int(config["bounds"]["max_parallel"]),
            placement_seconds=budget.placement_s,
            lease_factor=budget.lease_factor,
            read_p0=lambda: p0_waiting(queue),
            read_previous=lambda: previous_pass(queue),
            keep_previous=lambda mark: keep_pass(queue, mark),
            stage=stage_writer(memory, clock),
            runner_fit=partial(runners_that_fit, memory),
            stored_min_lanes=config["lane_bounds"]["min_lanes"],
            stored_max_lanes=config["lane_bounds"]["max_lanes"],
            queue_low_seconds=config["lane_bounds"]["queue_low_seconds"],
            read_stored=lambda: stored_lines(queue),
            load_readers=reader_loader(
                env,
                config,
                load_queue_config,
                partial(
                    load_second_reader_lines,
                    queue=queue,
                    env=env,
                    now=clock,
                    limits_store=limits_store,
                ),
                load_packaged_contract_section(
                    "node_lane_fill_tick_effect", "open_changes"
                ),
            ),
            not_workers=tuple(
                cast(
                    "Mapping[str, Sequence[str]]",
                    load_packaged_contract_section(
                        "node_lane_fill_tick_effect", "floor_count"
                    ),
                )["not_workers"]
            ),
        )
        try:
            result = handler.handle(request)
        finally:
            # After the placements, so no row holds back a start; written also when the pass fails part way.
            batch.flush()
    except (ValueError, OSError, RuntimeError, NodeOverlayError) as exc:
        result = _refusal_result(
            args.min_lanes,
            EnumLaneFillRefusal.STORE_UNAVAILABLE,
            f"{type(exc).__name__}: {exc}"[:300],
            dry_run=args.dry_run,
        )
    # After the pass, refused ones included: the parent lane hears which lines it left waiting or closed.
    if report is not None:
        result = report(result)
    return finish(result, state_dir)


if __name__ == "__main__":
    raise SystemExit(main())
