# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lane fill-tick pass: the running count, the room, the lease and the placement (OMN-28003).

The orchestrator's fill_tick.py sent queued lines until the running count reached the floor, never above the ceiling.
This handler keeps that rule and takes everything else from the declared lane queue: the lines are the lab fill's shared
store, the running count is the ledger's bus read, and the plan and launch steps are the queue's own
(``plan_tick`` and ``launch_tick``), so a line is leased once, placed once and settled the way the scheduled fill settles it.
Nothing is read from a scratch file. An input the pass cannot read ends it before any line is leased.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    REASON_CHARS,
    LaneQueueError,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    EnumLaneFillRefusal,
    ModelLaneFillRefusal,
    ModelLaneFillTickRequest,
    ModelLaneFillTickResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolLaneLauncher,
    ProtocolLanePlanner,
    ProtocolLaneRowsReader,
    ProtocolPlacerFactory,
    ProtocolSettingsReader,
)

#: A settings reader that finds no row says this; every other failure to read the store is an unavailable store.
SETTINGS_ABSENT_TEXT = "holds none"
#: A placer factory that finds this host without the runner starts its text with this.
RUNNER_ABSENT_PREFIX = "runner:"


def _left(lane: str, reason: str) -> str:
    """One P0 line left unplaced, on one line of the pass's output."""
    return f"{lane}: {' '.join(reason.split())[:REASON_CHARS]}"


class HandlerLaneFillTick:
    """The whole pass. Every collaborator is a constructor parameter, so a test runs it with no host and no store."""

    def __init__(
        self,
        *,
        read_settings: ProtocolSettingsReader,
        read_lanes: ProtocolLaneRowsReader,
        make_placer: ProtocolPlacerFactory,
        plan: ProtocolLanePlanner,
        launch: ProtocolLaneLauncher,
        now: datetime,
        lookback_seconds: int,
        clock: Callable[[], datetime],
        last_start: datetime,
        wave_size: int,
        placement_seconds: int,
        read_p0: Callable[[], Sequence[str]],
    ) -> None:
        self._read_settings = read_settings
        self._read_lanes = read_lanes
        self._make_placer = make_placer
        self._plan = plan
        self._launch = launch
        self._now = now
        self._lookback_seconds = lookback_seconds
        self._clock = clock
        self._last_start = last_start
        self._wave_size = wave_size
        self._placement_seconds = placement_seconds
        self._read_p0 = read_p0

    def _placeable(self) -> tuple[int, float]:
        """The lines this pass can still start, in whole waves, and the seconds left until its last start time."""
        left = (self._last_start - self._clock()).total_seconds()
        if left < 0:
            return 0, left
        return self._wave_size * (1 + int(left // self._placement_seconds)), left

    def handle(self, request: ModelLaneFillTickRequest) -> ModelLaneFillTickResult:
        def refused(
            kind: EnumLaneFillRefusal,
            detail: str,
            *,
            ceiling: int = 0,
            running: int = 0,
        ) -> ModelLaneFillTickResult:
            return ModelLaneFillTickResult(
                min_lanes=request.min_lanes,
                ceiling=ceiling,
                running=running,
                room=0,
                leased=0,
                placed=0,
                pending=0,
                refusal=ModelLaneFillRefusal(kind=kind, detail=detail),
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
        ceiling = min(request.max_lanes, settings.max_running_lanes)

        # A minute ahead, so a row stamped by a host whose clock runs fast is inside the last window.
        until = self._now + timedelta(minutes=1)
        try:
            lanes = self._read_lanes(
                until - timedelta(seconds=self._lookback_seconds), until
            )
        except LaneQueueInputError as exc:
            return refused(
                EnumLaneFillRefusal.LANES_UNREADABLE, str(exc), ceiling=ceiling
            )
        running = len(lanes.running)
        room = max(0, min(request.min_lanes, ceiling) - running)

        try:
            placer = self._make_placer(settings)
        except LaneQueueInputError as exc:
            kind = (
                EnumLaneFillRefusal.RUNNER_ABSENT
                if str(exc).startswith(RUNNER_ABSENT_PREFIX)
                else EnumLaneFillRefusal.STORE_UNAVAILABLE
            )
            return refused(kind, str(exc), ceiling=ceiling, running=running)

        if request.dry_run:
            return ModelLaneFillTickResult(
                min_lanes=request.min_lanes,
                ceiling=ceiling,
                running=running,
                room=room,
                leased=0,
                placed=0,
                pending=0,
                dry_run=True,
            )

        late = ""
        capacity, left = self._placeable()
        if room and not capacity:
            late = (
                f"no placement can start: the pass is {-left:.0f} s past its last start time, "
                f"with {room} under the floor"
            )
        room = min(room, capacity)

        try:
            plan = self._plan(room, lanes)
            launched = self._launch(plan, placer, request.run_seconds)
        except LaneQueueError as exc:
            return refused(
                EnumLaneFillRefusal.LINE_REFUSED,
                str(exc),
                ceiling=ceiling,
                running=running,
            )
        return ModelLaneFillTickResult(
            min_lanes=request.min_lanes,
            ceiling=ceiling,
            running=running,
            room=room,
            leased=plan.leased,
            placed=launched.placed,
            pending=plan.pending,
            p0_unplaced=tuple(
                _left(each.lane, each.reason) for each in launched.p0_unplaced
            ),
            placed_lanes=tuple(
                p.lane for p in launched.placements if p.outcome == "placed"
            ),
            queue_empty=running + launched.placed < request.min_lanes
            and plan.pending == 0,
            shortfall=late or launched.shortfall,
        )


__all__ = ["HandlerLaneFillTick"]
