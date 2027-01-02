# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lane fill-tick pass: the running count, the room, the lease and the placement (OMN-28003).

The orchestrator's fill_tick.py sent queued lines until the running count reached the floor, never above the ceiling.
This handler keeps that rule and takes everything else from the declared lane queue: the lines are the lab fill's shared
store, the running count is the ledger's bus read, and the plan and launch steps are the queue's own
(``plan_tick`` and ``launch_tick``), so a line is leased once, placed once and settled the way the scheduled fill settles it.
Nothing is read from a scratch file. An input the pass cannot read ends it before any line is leased.
A pass that read the count ends with the floor step (``handler_floor_backfill``).
Each step's ``STAGE`` line says its seconds, and the same is kept with the previous-pass record as the step ends, so the
next pass prints how far a pass got that was killed before it could.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, cast

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_operating_limits import ModelFillPodLimits
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    REASON_CHARS,
    LaneQueueError,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    EnumLaneBoundSource,
    EnumLaneFillRefusal,
    ModelLaneFillTickRequest,
    ModelLaneFillTickResult,
    ModelPassReached,
    ModelPreviousPass,
    ModelQueueLow,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolFloorKeeper,
    ProtocolLaneLauncher,
    ProtocolLanePlanner,
    ProtocolLaneRowsReader,
    ProtocolLaneSettler,
    ProtocolPendingLines,
    ProtocolPlacerFactory,
    ProtocolReaderLoader,
    ProtocolSettingsReader,
)

#: A settings reader that finds no row says this; every other failure to read the store is an unavailable store.
SETTINGS_ABSENT_TEXT = "holds none"
#: A placer factory that finds this host without the runner starts its text with this.
RUNNER_ABSENT_PREFIX = "runner:"
_MIB = 1024 * 1024


def _not_a_worker(name: str, prefixes: tuple[str, ...]) -> bool:
    """Whether a running lane is no worker: a live run no claim names is known by its run id (``rlane-<lane>-<hex>``)."""
    return name.removeprefix("rlane-").startswith(prefixes)


def _ended_since(
    previous: ModelPreviousPass | None,
    lanes: ModelLaneRows,
    settled: Sequence[str],
    not_workers: tuple[str, ...],
) -> int:
    """The remote lanes that ended since the previous pass: a TERMINAL it did not read, or one this pass writes.

    Only a lane that could have been counted as running is one: its CLAIM names a host, and no newer CLAIM of it is open.
    With no previous pass there is nothing to count from.
    """
    if previous is None or previous.read_at is None:
        return 0
    closed = {
        claim.lane
        for claim in lanes.remote_claims
        if (end := lanes.terminal_at.get(claim.lane)) is not None
        and end >= claim.at
        and end > previous.read_at
    }
    gone = (closed | set(settled)) - set(previous.settled)
    return len([lane for lane in gone if not _not_a_worker(lane, not_workers)])


def _placed_since(
    lanes: ModelLaneRows, since: datetime, not_workers: tuple[str, ...]
) -> int:
    """The remote worker lanes whose newest CLAIM is after ``since``: the placements of that time."""
    return sum(
        claim.at > since and not _not_a_worker(claim.lane, not_workers)
        for claim in lanes.remote_claims
    )


class _PassRecord:
    """One pass's timed ``STAGE`` lines, and the copy of them kept with the previous-pass record.

    With no ``mark`` (a dry run, or a record the store did not answer) nothing is kept until the pass places.
    """

    def __init__(
        self,
        *,
        mark: ModelPreviousPass | None,
        clock: Callable[[], datetime],
        stage: Callable[[str], None],
        keep: Callable[[ModelPreviousPass], None],
    ) -> None:
        self._clock = clock
        self._stage = stage
        self._keep = keep
        self._mark = mark
        self._since = clock()
        self._reached = ModelPassReached(started_at=self._since)
        self._write()

    def done(self, step: str, text: str = "") -> None:
        """One step ended: its ``STAGE`` line (``text``, else its name) with the seconds since the step before it."""
        now = self._clock()
        seconds = round((now - self._since).total_seconds(), 1)
        self._since = now
        self._stage(f"{text or step} seconds={seconds:.1f}")
        self._reached = self._reached.model_copy(
            update={
                "stage": step,
                "seconds": {**self._reached.seconds, step: seconds},
            }
        )
        self._write()

    def placed(self, mark: ModelPreviousPass) -> None:
        """This pass placed: the next one counts ended lanes from ``mark``."""
        self._mark = mark.model_copy(update={"reached": self._reached})
        self._keep(self._mark)

    def end(self) -> None:
        """The pass returned, so its own log says what happened."""
        self._reached = self._reached.model_copy(update={"ended": True})
        self._write()

    def _write(self) -> None:
        if self._mark is not None:
            self._mark = self._mark.model_copy(update={"reached": self._reached})
            self._keep(self._mark)


def _cut_text(reached: ModelPassReached) -> str:
    """The ``STAGE`` line of a pass that never returned."""
    parts = "".join(f" {name}={took:.1f}" for name, took in reached.seconds.items())
    return (
        f"previous-pass-cut started={reached.started_at:%Y-%m-%dT%H:%M:%SZ} "
        f"reached={reached.stage}{parts}"
    )


def _left(lane: str, reason: str) -> str:
    """One P0 line left unplaced, on one line of the pass's output."""
    return f"{lane}: {' '.join(reason.split())[:REASON_CHARS]}"


def stored_lines(queue: ProtocolPendingLines) -> int | None:
    """The lines waiting in the queue's store; one that cannot be read is named on stderr and warns of nothing."""
    try:
        return len(queue.pending())
    except (ValueError, OSError, RuntimeError, NodeOverlayError) as exc:
        sys.stderr.write(f"fill-tick STORED-UNREAD {type(exc).__name__}: {exc}\n")
        return None


def reader_loader(
    env: Mapping[str, str],
    config: Mapping[str, Any],
    load_config: Callable[[str], Mapping[str, Any]],
    load_lines: Callable[..., object],
    open_changes: object,
) -> ProtocolReaderLoader:
    """The queue's second-reader read as this pass runs it (OMN-27838).

    This pass's own config is rooted at its state directory, which holds no clone: the read's ``pr_state`` alone is
    rooted at ``OMNI_HOME``. Customer changes go first, by the words the open-change step orders by.
    """

    def load(
        free: int, lanes: ModelLaneRows, window: tuple[datetime, datetime], /
    ) -> None:
        registry_root = env.get("OMNI_HOME", "").strip()
        if not registry_root:
            sys.stderr.write("lane-queue SECOND-READER-OFF: OMNI_HOME is not set\n")
            return
        ordered = cast("Mapping[str, Sequence[Sequence[str]]]", open_changes)
        load_lines(
            config={**config, "pr_state": load_config(registry_root)["pr_state"]},
            lanes=lanes,
            lanes_window=window,
            free_places=free,
            first_terms=tuple(ordered["order_terms"][0]),
        )

    return load


class HandlerLaneFillTick:
    """The whole pass. Every collaborator is a constructor parameter, so a test runs it with no host and no store."""

    def __init__(
        self,
        *,
        read_settings: ProtocolSettingsReader,
        read_lanes: ProtocolLaneRowsReader,
        settle_lanes: ProtocolLaneSettler,
        make_placer: ProtocolPlacerFactory,
        plan: ProtocolLanePlanner,
        launch: ProtocolLaneLauncher,
        now: datetime,
        lookback_seconds: int,
        clock: Callable[[], datetime],
        last_start: datetime,
        wave_size: int,
        lease_factor: int,
        placement_seconds: int,
        read_p0: Callable[[], Sequence[str]],
        keep_floor: ProtocolFloorKeeper,
        read_previous: Callable[[], ModelPreviousPass | None],
        keep_previous: Callable[[ModelPreviousPass], None],
        stage: Callable[[str], None] = lambda _text: None,
        runner_fit: Callable[[], int | None] = lambda: None,
        stored_min_lanes: int | None = None,
        stored_max_lanes: int | None = None,
        queue_low_seconds: int | None = None,
        read_stored: Callable[[], int | None] = lambda: None,
        not_workers: tuple[str, ...] = (),
        load_readers: ProtocolReaderLoader = lambda _free, _lanes, _window: None,
    ) -> None:
        self._read_settings = read_settings
        self._read_lanes = read_lanes
        self._settle_lanes = settle_lanes
        self._make_placer = make_placer
        self._plan = plan
        self._launch = launch
        self._now = now
        self._lookback_seconds = lookback_seconds
        self._clock = clock
        self._last_start = last_start
        self._wave_size = wave_size
        self._lease_factor = lease_factor
        self._placement_seconds = placement_seconds
        self._read_p0 = read_p0
        self._keep_floor = keep_floor
        self._read_previous = read_previous
        self._keep_previous = keep_previous
        self._stage = stage
        self._runner_fit = runner_fit
        self._stored_min_lanes = stored_min_lanes
        self._stored_max_lanes = stored_max_lanes
        self._queue_low_seconds = queue_low_seconds
        self._read_stored = read_stored
        self._not_workers = not_workers
        self._load_readers = load_readers

    @staticmethod
    def runner_capacity(
        limits: ModelFillPodLimits,
        *,
        limit_bytes: int | None,
        used_bytes: int | None,
    ) -> int:
        """Each placement leaves a runner in this pod, including across queue waves."""
        if limit_bytes is None or used_bytes is None:
            return limits.max_runners
        left = limit_bytes - used_bytes - limits.reserve_mib * _MIB
        return min(limits.max_runners, max(0, left // (limits.runner_mib * _MIB)))

    @staticmethod
    def memory_fields(
        stage: str,
        limits: ModelFillPodLimits,
        *,
        used_bytes: int | None,
        peak_bytes: int | None,
        limit_bytes: int | None,
    ) -> str:
        """Report the budget once and the current working set at each stage."""
        fields = "" if used_bytes is None else f" mem_mib={used_bytes // _MIB}"
        if peak_bytes is not None:
            fields += f" peak_mib={peak_bytes // _MIB}"
        if stage.startswith("settings-read "):
            fields += (
                f" runner_mib={limits.runner_mib} reserve_mib={limits.reserve_mib}"
                f" max_runners={limits.max_runners}"
            )
            if limit_bytes is not None:
                fields += f" memory_limit_bytes={limit_bytes}"
        return fields

    def _placeable(self) -> tuple[int, float]:
        """The lines this pass can still start, in whole waves, and the seconds left until its last start time."""
        left = (self._last_start - self._clock()).total_seconds()
        if left < 0:
            return 0, left
        return self._wave_size * (1 + int(left // self._placement_seconds)), left

    def _queue_low(self, lanes: ModelLaneRows, placed: int) -> ModelQueueLow | None:
        """The warning, when the lines left stored are fewer than the lanes placed in the warning time."""
        if self._queue_low_seconds is None:
            return None
        # The lane rows reach no further back than the lookback, so a longer time would count short.
        seconds = min(self._queue_low_seconds, self._lookback_seconds)
        since = self._now - timedelta(seconds=seconds)
        placements = placed + _placed_since(lanes, since, self._not_workers)
        stored = self._read_stored()
        if stored is None or stored >= placements:
            return None
        return ModelQueueLow(stored=stored, placements=placements, seconds=seconds)

    def handle(self, request: ModelLaneFillTickRequest) -> ModelLaneFillTickResult:
        previous = self._read_previous()
        if previous and previous.reached and not previous.reached.ended:
            self._stage(_cut_text(previous.reached))
        record = _PassRecord(
            mark=None if request.dry_run else previous,
            clock=self._clock,
            stage=self._stage,
            keep=self._keep_previous,
        )
        try:
            result = self._pass(request, previous, record)
        except Exception:
            # A pass that raised prints its refusal; only a killed one, which raises none of these, is left open.
            record.end()
            raise
        record.end()
        return result

    def _pass(
        self,
        request: ModelLaneFillTickRequest,
        previous: ModelPreviousPass | None,
        record: _PassRecord,
    ) -> ModelLaneFillTickResult:
        # The settings store's floor and ceiling win; the command line holds only for a bound the store holds none of.
        min_lanes, floor_source = request.min_lanes, EnumLaneBoundSource.COMMAND_LINE
        if self._stored_min_lanes is not None:
            min_lanes, floor_source = self._stored_min_lanes, EnumLaneBoundSource.STORE
        max_lanes, ceiling_source = request.max_lanes, EnumLaneBoundSource.COMMAND_LINE
        if self._stored_max_lanes is not None:
            max_lanes, ceiling_source = (
                self._stored_max_lanes,
                EnumLaneBoundSource.STORE,
            )

        def refused(
            kind: EnumLaneFillRefusal,
            detail: str,
            *,
            ceiling: int | None = None,
            running: int = 0,
        ) -> ModelLaneFillTickResult:
            return ModelLaneFillTickResult.refused_pass(
                kind,
                detail,
                dry_run=request.dry_run,
                min_lanes=min_lanes,
                floor_source=floor_source,
                ceiling_source=ceiling_source,
                ceiling=ceiling,
                running=running,
                # A refused pass places nothing, so every waiting P0 line is left with the pass's own refusal.
                p0_unplaced=tuple(
                    _left(lane, f"{kind.value}: {detail}") for lane in self._read_p0()
                ),
            )

        try:
            settings = self._read_settings()
        except LaneQueueInputError as exc:
            kind = (
                EnumLaneFillRefusal.SETTINGS_ABSENT
                if SETTINGS_ABSENT_TEXT in str(exc)
                else EnumLaneFillRefusal.STORE_UNAVAILABLE
            )
            return refused(kind, str(exc))
        record.done("settings-read")
        ceiling = min(max_lanes, settings.max_running_lanes)
        if settings.max_running_lanes < max_lanes:
            ceiling_source = EnumLaneBoundSource.STORE

        # A minute ahead, so a row stamped by a host whose clock runs fast is inside the last window.
        until = self._now + timedelta(minutes=1)
        since = until - timedelta(seconds=self._lookback_seconds)
        try:
            lanes = self._read_lanes(since, until)
            record.done("lane-rows-read")
            # The hosts' processes are the count: a CLAIM says a lane was sent, never that it still runs (OMN-26673).
            settled = self._settle_lanes(lanes)
            record.done("host-settle")
        except LaneQueueInputError as exc:
            return refused(
                EnumLaneFillRefusal.LANES_UNREADABLE, str(exc), ceiling=ceiling
            )
        others = sum(_not_a_worker(name, self._not_workers) for name in settled.running)
        running = len(settled.running) - others
        reading: dict[str, Any] = {
            "not_workers": others,
            "live": settled.live,
            "unread_hosts": settled.unread,
            "settled_lanes": tuple(f"{e.lane}:{e.outcome}" for e in settled.endings),
        }
        self._stage(f"lanes-read running={running}")
        floor_bound = min(min_lanes, ceiling)
        endings = tuple(e.lane for e in settled.endings)
        ended = _ended_since(previous, lanes, endings, self._not_workers)
        # Lanes end faster than passes come, so filling to the floor alone leaves the average under it (OMN-28003 AC11).
        # A count at the floor with lanes ending is under it before the next pass, so it replaces them too (OMN-19998).
        free = max(0, ceiling - running - others)
        room = max(0, min(free, floor_bound - running + ended))

        try:
            placer = self._make_placer(settings)
        except LaneQueueInputError as exc:
            kind = (
                EnumLaneFillRefusal.RUNNER_ABSENT
                if str(exc).startswith(RUNNER_ABSENT_PREFIX)
                else EnumLaneFillRefusal.STORE_UNAVAILABLE
            )
            return self._floor_of_refusal(
                refused(kind, str(exc), ceiling=ceiling, running=running), request
            )
        record.done("placer-ready")

        if request.dry_run:
            return ModelLaneFillTickResult(
                min_lanes=min_lanes,
                floor_source=floor_source,
                ceiling_source=ceiling_source,
                ceiling=ceiling,
                running=running,
                room=room,
                ended=ended,
                leased=0,
                placed=0,
                pending=0,
                dry_run=True,
                **reading,
            )

        # Before the lease, so this pass can take a reading line; before the start time is judged, so its read counts.
        if free:
            self._load_readers(free, lanes, (since, until))

        late = ""
        capacity, left = self._placeable()
        if room and not capacity:
            late = (
                f"no placement can start: the pass is {-left:.0f} s past its last start time, "
                f"with {room} under the floor"
            )
        room = min(room, capacity)
        width = max(0, ceiling - running - others)
        # Each placement leaves a runner in this pod, so the pass starts no more than its memory holds (AC12).
        fit = self._runner_fit()
        if fit is not None:
            if room and not fit:
                late = f"no placement can start: the pod's memory holds no runner, with {room} under the floor"
            room, width = min(room, fit), min(width, fit)
        # Lines the brief rules refuse place nothing, so the pass leases more than its room and stops when the room is full.
        lease = room * self._lease_factor

        self._stage(
            f"placement-start room={room} fit={'unbounded' if fit is None else fit}"
        )
        try:
            # The plan's ticket fence reads the running lanes the hosts report, as the count does.
            plan = self._plan(lease, lanes._replace(running=frozenset(settled.running)))
            record.done("plan-done")
            # The floor is the target and the ceiling the bound: lines are tried side by side up to the ceiling's room, so the
            # refused ones of a wave cost no second wave inside the pass's short start window (OMN-19998).
            launched = self._launch(plan, placer, room, width)
        except LaneQueueError as exc:
            return self._floor_of_refusal(
                refused(
                    EnumLaneFillRefusal.LINE_REFUSED,
                    str(exc),
                    ceiling=ceiling,
                    running=running,
                ),
                request,
            )
        result = ModelLaneFillTickResult(
            min_lanes=min_lanes,
            floor_source=floor_source,
            ceiling_source=ceiling_source,
            ceiling=ceiling,
            running=running,
            room=room,
            ended=ended,
            leased=plan.leased,
            placed=launched.placed,
            pending=plan.pending,
            p0_unplaced=tuple(
                _left(each.lane, each.reason) for each in launched.p0_unplaced
            ),
            placed_lanes=tuple(
                p.lane for p in launched.placements if p.outcome == "placed"
            ),
            queue_empty=running + launched.placed < min_lanes and plan.pending == 0,
            shortfall=late or launched.shortfall,
            **reading,
        )
        record.done(
            "placement-done",
            f"placement-done leased={plan.leased} placed={launched.placed} "
            f"pending={plan.pending - launched.placed}",
        )
        record.placed(ModelPreviousPass(read_at=self._now, settled=endings))
        self._stage("backfill-start")
        floor = self._keep_floor(
            ModelFloorBackfillRequest(
                count=running + launched.placed,
                floor=floor_bound,
                pending=plan.pending - launched.placed,
                unfilled=max(0, room - launched.placed),
                claimed_tickets=tuple(sorted(lanes.claimed_tickets)),
                remote_claims=lanes.remote_claims,
                running_claims=tuple(
                    c for c in lanes.open_claims if c.lane in settled.running
                ),
            )
        )
        record.done("backfill-done", f"backfill-done stored={len(floor.stored)}")
        return result.model_copy(
            update={
                "floor": floor,
                # Read after the floor step, so the lines it stored count.
                "queue_low": self._queue_low(lanes, launched.placed),
                "queue_empty": result.queue_empty and not floor.stored,
            }
        )

    def _floor_of_refusal(
        self, result: ModelLaneFillTickResult, request: ModelLaneFillTickRequest
    ) -> ModelLaneFillTickResult:
        """A pass refused after it read the count still counts toward the floor alarm; it derives nothing."""
        if result.refusal is None or result.ceiling is None or request.dry_run:
            return result
        floor = self._keep_floor(
            ModelFloorBackfillRequest(
                count=result.running,
                floor=min(result.min_lanes, result.ceiling),
                pending=0,
                refusal=result.refusal.kind.value,
            )
        )
        return result.model_copy(update={"floor": floor})


__all__ = ["HandlerLaneFillTick", "reader_loader", "stored_lines"]
