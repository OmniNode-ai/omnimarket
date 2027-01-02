# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one owner of the lab hosts' free places and of the lanes waiting for one (OMN-28003).

Both are rows of the store every launching host shares, each written under a conditional write. ``store`` answers
None where the deployment declares no shared store; every launcher then places from its own reading alone. A store
that is declared and cannot be read leaves no room.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from omnimarket.handlers.node_timeouts_reader import load_node_timeouts
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.lane_place.model_lane_place import (
    EnumLanePlaceOperation,
    ModelLanePlaceRequest,
    ModelLanePlaceResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_live_settings import (
    LIVE_OVERLAY_SECTION,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_orchestrator import (
    overlay_from_roots,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
    live_store,
)

NODE = "node_lane_place_effect"


class HandlerLanePlace:
    """Take, give back or read a place, and record or read a lane that waits for one."""

    def handle(self, request: ModelLanePlaceRequest) -> ModelLanePlaceResult:
        return self.judge(
            request, open_store=self.declared_store, now=lambda: datetime.now(UTC)
        )

    def declared_store(
        self, echo: Callable[[str], None] = print
    ) -> ProtocolFloorStateStore | None:
        """The fill's live store where the deployment's overlay declares one, else None."""
        if LIVE_OVERLAY_SECTION not in (overlay_from_roots() or {}):
            echo("REMOTE-LANE-PLACES-UNLEASED: no shared place store is declared here")
            return None
        return live_store(process_environment())

    def judge(
        self,
        request: ModelLanePlaceRequest,
        *,
        open_store: Callable[[], ProtocolFloorStateStore | None],
        now: Callable[[], datetime],
    ) -> ModelLanePlaceResult:
        """One request over the caller's store and clock."""
        try:
            return self._judge(request, open_store, now)
        except (FloorFillUnreadableError, ValueError, KeyError, OSError) as exc:
            return ModelLanePlaceResult(
                host=request.host, room=0, unreadable=f"{type(exc).__name__}: {exc}"
            )

    def _judge(
        self,
        request: ModelLanePlaceRequest,
        open_store: Callable[[], ProtocolFloorStateStore | None],
        now_of: Callable[[], datetime],
    ) -> ModelLanePlaceResult:
        if request.operation in (
            EnumLanePlaceOperation.WAIT,
            EnumLanePlaceOperation.WAITING,
            EnumLanePlaceOperation.CLEAR,
        ):
            return self._judge_waiting(request, open_store, now_of)
        free = request.slots
        if request.cap > 0:
            free = min(free, request.cap - request.placed)
        store = open_store()
        if store is None:
            room = max(0, free)
            return ModelLanePlaceResult(
                host=request.host,
                room=room,
                taken=request.operation is EnumLanePlaceOperation.TAKE and room > 0,
            )
        #: How long after its take a lane may still be missing from a reading a launcher places from.
        unseen_window = timedelta(seconds=load_node_timeouts(NODE).get("place_unseen"))
        key = f"lane-place:{request.host}"
        # A lost conditional write means another launcher wrote the row: read it again and judge again.
        for _ in range(64):
            read = store.load(key)
            now = now_of()
            rows = json.loads(read.payload) if read.payload else {}
            live = {
                holder: (taken, until)
                for holder, (taken, until) in rows.items()
                if datetime.fromisoformat(until) > now
            }
            unseen = sum(
                datetime.fromisoformat(taken) > now - unseen_window
                for taken, _until in live.values()
            )
            room = max(0, free - unseen)
            if request.cap > 0:
                room = max(0, min(room, request.cap - len(live)))
            taken = False
            if request.operation is EnumLanePlaceOperation.READ:
                return ModelLanePlaceResult(host=request.host, room=room)
            if request.operation is EnumLanePlaceOperation.TAKE:
                if not room:
                    return ModelLanePlaceResult(host=request.host, room=0)
                until = now + timedelta(seconds=request.lease_seconds)
                live[request.holder] = (now.isoformat(), until.isoformat())
                taken = True
            elif live.pop(request.holder, None) is None:
                return ModelLanePlaceResult(host=request.host, room=room)
            if store.compare_and_set(
                key, read.version, read.version + 1, json.dumps(live, sort_keys=True)
            ):
                return ModelLanePlaceResult(host=request.host, room=room, taken=taken)
        raise ValueError("place-row-contended")

    def _judge_waiting(
        self,
        request: ModelLanePlaceRequest,
        open_store: Callable[[], ProtocolFloorStateStore | None],
        now_of: Callable[[], datetime],
    ) -> ModelLanePlaceResult:
        """One row per lane that waits for a place: the launching host that queued it, until its entry lapses."""
        store = open_store()
        if store is None:
            return ModelLanePlaceResult()
        key = f"lane-waiting:{request.lane}"
        for _ in range(64):
            read = store.load(key)
            now = now_of()
            entry = json.loads(read.payload) if read.payload else {}
            live = bool(entry) and datetime.fromisoformat(entry["until"]) > now
            waits_on = str(entry["launcher"]) if live else ""
            other = "" if waits_on == request.launcher else waits_on
            if request.operation is EnumLanePlaceOperation.WAITING:
                return ModelLanePlaceResult(waiting_on=other)
            if request.operation is EnumLanePlaceOperation.WAIT:
                if other:
                    return ModelLanePlaceResult(waiting_on=other)
                until = now + timedelta(seconds=request.lease_seconds)
                entry = {"launcher": request.launcher, "until": until.isoformat()}
            elif waits_on != request.launcher:
                return ModelLanePlaceResult(waiting_on=other)
            else:
                entry = {}
            if store.compare_and_set(
                key, read.version, read.version + 1, json.dumps(entry, sort_keys=True)
            ):
                return ModelLanePlaceResult(
                    taken=request.operation is EnumLanePlaceOperation.WAIT
                )
        raise ValueError("waiting-row-contended")


__all__ = ["HandlerLanePlace"]
