# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who gets the places of one lane queue plan, and why a line got none (OMN-26962)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolQueueRows,
)

#: The row's reason of a line a plan did not lease because another lane or line holds its ticket or pull request.
HELD_TICKET = "not taken: another lane or line holds its ticket"
HELD_PR = "not taken: a live lane or line holds its pull request"


class HandlerQueuePlaces:
    """Group the ranked leases without letting a reservation compete with a higher rank on its host."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR

    def handle(self, request: ModelQueuePlacesRequest) -> ModelQueuePlaces:
        take = tuple(lane for lane in request.waiting if lane in request.hosts)
        marked = tuple(lane for lane, rank in request.waiting.items() if rank == 0)
        p0_taken = tuple(lane for lane in marked if lane in request.hosts)
        p0_hosts = {request.hosts[lane] for lane in p0_taken}
        places = request.places or 0
        groups: dict[int | None, list[str]] = {}
        for lane in take:
            rank, host = request.waiting[lane], request.hosts[lane]
            # Only the oldest ordinary lines immediately following P0 may share its group.
            # A pool placement can use either pin, so both hosts must be distinct and pinned.
            if (
                rank is None
                and places
                and groups.keys() == {0}
                and request.pool_host not in p0_hosts
                and host != request.pool_host
                and host not in p0_hosts
            ):
                groups[0].append(lane)
                places -= 1
            else:
                groups.setdefault(rank, []).append(lane)
        return ModelQueuePlaces(
            take=take,
            marked=marked,
            p0_taken=p0_taken,
            groups=tuple(tuple(group) for group in groups.values()),
        )

    def admit(
        self,
        queue: ProtocolQueueRows,
        placer: str,
        lane: str,
        row: Mapping[str, Any],
        *,
        resumed: bool,
        busy: bool,
        by_pr: bool,
        full_reason: str,
    ) -> bool:
        """Keep or take an eligible lease. Yield an unstarted reservation if it lost its turn."""
        if not busy and not full_reason:
            return resumed or queue.lease(lane, placer)
        reason = (HELD_PR if by_pr else HELD_TICKET) if busy else full_reason
        if resumed:
            queue.release(lane, placer, reason, counted=False, unstarted_only=True)
        else:
            # Clear an expired hold even when the run is full. Do not rewrite an unchanged row.
            previous = row.get("reason", "")
            if not busy:
                if previous not in (HELD_PR, HELD_TICKET):
                    return False
                reason = ""
            if previous != reason and queue.lease(lane, placer):
                queue.release(lane, placer, reason, counted=False)
        return False

    def not_taken(
        self,
        queue: ProtocolQueueRows,
        lane: str,
        *,
        refused: str,
        unsettled: Collection[str],
        held_draft: Collection[str],
        full: bool,
        room: int,
        now: datetime,
    ) -> str:
        """Why a plan did not lease a P0 line, read from the line's row as the plan left it."""
        row = queue.row(lane) or {}
        said = str(row.get("reason", ""))
        if row.get("state") == refused:
            return said
        if lane in held_draft:
            return (
                "not taken: the change it repairs is a draft, waits for the ready list"
            )
        if lane in unsettled:
            return "not taken: a send of it was started and has not settled"
        until = row.get("expires_at") or row.get("not_before")
        if until and datetime.fromisoformat(str(until)) > now:
            return said or f"not taken: another run holds its lease until {until}"
        if full:
            return f"not taken: no room left (room {room})"
        # A lane line writes its line breaks as a literal ``\\n`` between tab cells.
        brief = (queue.document(lane) or "").replace("\\n", "\n").replace("\t", "\n")
        held = HELD_PR if second_lane_prs(brief) else HELD_TICKET
        return f"{held}, or took its lease"

    def with_limits(
        self, config: Mapping[str, Any], limits: ModelLaneQueueLimits
    ) -> dict[str, Any]:
        """``config`` with the stored limits: the plan's and launch's in its bounds, the fill-tick's beside them."""
        return {
            **config,
            "bounds": {
                **config["bounds"],
                **limits.model_dump(
                    include={"max_parallel", "ordinary_places"}, exclude_none=True
                ),
            },
            "lane_bounds": limits.model_dump(
                include={"min_lanes", "max_lanes", "queue_low_seconds"}
            ),
        }


__all__ = ["HELD_PR", "HELD_TICKET", "HandlerQueuePlaces"]
