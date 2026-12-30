# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the waiting report reads and writes around one fill pass (OMN-28116).

It hears each line the pass closes through the queue's own hooks, times the first placement, reads the waiting lines from
the queue and appends the decision's one MSG through the append command the pass already holds. A dry run's report does
none of that. The reported keys, and
the pages not yet accepted, are one document of the queue's store, so the next pod sends the same bytes. Nothing here
stops a pass: a failure is named in the result.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelHolding,
    ModelLaneQueueLine,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    APPEND_CHARS,
    ledger_appender,
    placement_settings,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_waiting_report import (
    HandlerWaitingReport,
    WaitingLineReads,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    EnumLaneFillRefusal,
    ModelLaneFillTickResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_waiting_report import (
    ModelWaitingLine,
    ModelWaitingReportRequest,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
    ProtocolPlacerFactory,
)

#: The queue store's row of this report; no lane name starts with ``@``.
_STATE_KEY = "@waiting-report"
_SENT_KEPT = 2000


def _parent_of(place_flags: tuple[str, ...]) -> str:
    """The parent lane the stored placement settings give every lane, from their ``--parent`` flag."""
    for index, flag in enumerate(place_flags):
        if flag.startswith("--parent="):
            return flag.partition("=")[2]
        if flag == "--parent" and index + 1 < len(place_flags):
            return place_flags[index + 1]
    return ""


class WaitingReport(WaitingLineReads):
    def __init__(
        self,
        queue: HandlerFloorFillWorkQueue,
        config: Mapping[str, Any],
        env: Mapping[str, str],
        now: Callable[[], datetime],
        started: datetime,
        p0_after_s: int,
        *,
        decision: HandlerWaitingReport,
        dry_run: bool,
    ) -> None:
        self._queue = queue
        self._config = config
        self._env = env
        self._now = now
        self._started = started
        self._p0_after_s = p0_after_s
        self._decision = decision
        self._dry_run = dry_run
        self._closed: list[tuple[str, str]] = []
        self._holding: tuple[ModelHolding, ...] = ()
        self._placements: list[datetime] = []

    def closing(
        self, hook: Callable[[str, str, str], None], prefix: str = ""
    ) -> Callable[[str, str, str], None]:
        """``hook``, remembering the line it was told is closed."""

        def told(lane: str, ticket: str, reason: str) -> None:
            self._closed.append((lane, f"{prefix}{reason}"))
            hook(lane, ticket, reason)

        return told

    def closed_send(self, lane: str, _ticket: str, reason: str) -> None:
        """A send the pass closed; its ledger row is owed by the queue."""
        self._closed.append((lane, reason))

    def timing(self, make_placer: ProtocolPlacerFactory) -> ProtocolPlacerFactory:
        """``make_placer``, noting when each placement starts."""

        def make(settings: Any, /) -> Placer:
            place = make_placer(settings)

            def timed(line: ModelLaneQueueLine) -> tuple[int, str] | None:
                self._placements.append(self._now())
                return place(line)

            return timed

        return make

    def __call__(self, result: ModelLaneFillTickResult) -> ModelLaneFillTickResult:
        # The request's flag, not the result's: a result that lost it must still send nothing.
        if self._dry_run:
            return result
        try:
            named, failed = self._send(result)
        except Exception as exc:  # the report never stops the pass it reports on
            named, failed = (), f"{type(exc).__name__}: {exc}"[:300]
        return result.model_copy(
            update={"waiting_report": named, "waiting_report_failed": failed}
        )

    def _send(self, result: ModelLaneFillTickResult) -> tuple[tuple[str, ...], str]:
        stored = json.loads(self._queue.document(_STATE_KEY) or "{}")
        sent, held_sent = self._told_or_pending(stored)
        closed = tuple(
            ModelWaitingLine.model_validate(each) for each in stored.get("unsent", [])
        ) + tuple(
            ModelWaitingLine(lane=lane, reason=reason, age_s=self._age(lane))
            for lane, reason in self._closed
        )
        refusal = result.refusal.kind if result.refusal else None
        # The room under the floor, before the pass's time cut it: a late pass had room and started nothing.
        # A refusal with no ceiling in force had no room to fill.
        room = 0
        if result.ceiling is not None:
            room = max(0, min(result.min_lanes, result.ceiling) - result.running)
        nothing = (
            room > 0
            and result.placed == 0
            and refusal is not EnumLaneFillRefusal.LANES_UNREADABLE
        )
        waiting = self._waiting(result, every=nothing)
        held = self._held()
        if not (closed or waiting or held or stored.get("pending")):
            return (), ""
        parent = _parent_of(placement_settings(self._queue).place_flags)
        if not parent:
            return (), "the placement settings name no --parent lane"
        first = min(self._placements, default=None)
        plan = self._decision.handle(
            ModelWaitingReportRequest(
                at=self._now(),
                sender=str(self._config["ledger_append"]["lane"]),
                parent=parent,
                closed=closed,
                waiting=waiting,
                held=held,
                nothing_placed=nothing,
                p0_after_s=self._p0_after_s,
                sent=sent,
                held_sent=held_sent,
                page_chars=APPEND_CHARS,
                first_placement_after_s=None
                if first is None
                else max(0, int((first - self._started).total_seconds())),
                spent_s=max(0, int((self._now() - self._started).total_seconds())),
            )
        )
        append = ledger_appender(self._config, self._env)
        return self._tell(stored, plan, append, key=_STATE_KEY, kept=_SENT_KEPT)


__all__ = ["WaitingReport"]
