# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one daily line when the runtime tick reaches its schedule (OMN-25163, OMN-22925).

The schedule is the daily line effect contract's ``schedule.cadence``: one run a day at that wall-clock time in that
time zone. The overlay's ``grace_seconds`` is how long after that time a tick may still start the day's run. A missing
overlay refuses once. A due tick builds and runs the daily line runner, returning a typed event that reports the
publication or names the failure, and logs one line saying which.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from typing import Literal
from zoneinfo import ZoneInfo

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.node_overlay_reader import NodeOverlayNotFoundError
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.model_daily_line import ModelDailyLinePublication
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_daily_line_compute import HandlerDailyLine
from omnimarket.nodes.node_daily_line_effect import (
    HandlerDailyLineRun,
    load_schedule,
)
from omnimarket.nodes.node_daily_line_effect import (
    build_runner as build_daily_line_runner,
)
from omnimarket.nodes.node_daily_line_scheduled_effect.models import (
    ModelDailyLineScheduleOverlay,
)

NODE_NAME = "node_daily_line_scheduled_effect"
#: The most characters one run event's detail carries.
DETAIL_LIMIT = 300

logger = logging.getLogger(__name__)


@cache
def _declared_slot() -> tuple[time, ZoneInfo]:
    """The effect contract's daily time and time zone, read once per process: every runtime tick asks."""
    schedule = load_schedule()
    return schedule.local_time(), ZoneInfo(schedule.cadence.time_zone)


class HandlerDailyLineScheduled:
    """Gate on the daily schedule, build the runner, publish one daily line and report."""

    def __init__(
        self,
        *,
        gate: ScheduleGate | None = None,
        build_runner: Callable[[], HandlerDailyLineRun] | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelDailyLineScheduleOverlay, environ=environ
        )
        self._build_runner = build_runner or (
            lambda: build_daily_line_runner(HandlerDailyLine(), environ)
        )
        self._clock = clock
        self._refusals = ScheduledOverlayRefusalLatch(NODE_NAME)
        self._ran_on: date | None = None

    def _due_day(self, now: datetime, grace_seconds: int) -> date | None:
        """The schedule's local day when ``now`` is in its window and that day has not run, else ``None``."""
        at, zone = _declared_slot()
        local = now.astimezone(zone)
        slot = datetime.combine(local.date(), at, zone)
        if not slot <= local < slot + timedelta(seconds=grace_seconds):
            return None
        return None if self._ran_on == local.date() else local.date()

    def _event(
        self,
        request: ModelRuntimeTick,
        fired_at: datetime,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        logger.log(
            logging.INFO if outcome == "completed" else logging.ERROR,
            "daily line scheduled run: node=%s outcome=%s scheduled_for=%s detail=%s",
            NODE_NAME,
            outcome,
            request.now.astimezone(UTC).isoformat(),
            detail,
        )
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=fired_at,
            outcome=outcome,
            detail=detail,
        )

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        try:
            overlay = self._gate.declaration()
            if not isinstance(overlay, ModelDailyLineScheduleOverlay):
                raise NodeOverlayNotFoundError(
                    f"{NODE_NAME}: the overlay is not a daily line schedule overlay"
                )
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            self._refusals.refuse(exc)
            return None
        self._refusals.recovered()
        day = self._due_day(request.now, overlay.grace_seconds)
        if day is None:
            return None
        self._ran_on = day
        # The run blocks for up to the node's 300 s limit: fired_at is when it began, so it is read before the run.
        fired_at = self._clock()
        try:
            publication = self._build_runner().run()
            detail = self._detail(publication)
        except Exception as exc:
            return self._event(
                request,
                fired_at,
                "failed",
                f"{type(exc).__name__}: {exc}"[:DETAIL_LIMIT],
            )
        return self._event(request, fired_at, "completed", detail)

    @staticmethod
    def _detail(publication: ModelDailyLinePublication) -> str:
        """The published line's first non-blank line, then the unknown parts, in at most DETAIL_LIMIT characters."""
        first = next(
            (line for line in publication.line.splitlines() if line.strip()), ""
        )
        if not first:
            raise ValueError("the published daily line is empty")
        suffix = (
            f" (unknown: {','.join(publication.unknown_parts)})"
            if publication.unknown_parts
            else ""
        )
        return first[: max(DETAIL_LIMIT - len(suffix), 0)] + suffix


__all__: list[str] = ["HandlerDailyLineScheduled"]
