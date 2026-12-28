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
    """``places`` of a run go to the oldest free lines not marked P0, ahead of the P0 ones."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR

    def handle(self, request: ModelQueuePlacesRequest) -> ModelQueuePlaces:
        places = request.places or 0
        ordinary = [
            lane for lane in request.waiting if places and lane not in request.marked
        ]
        return ModelQueuePlaces(
            turns=(
                *((lane, True) for lane in ordinary),
                *((lane, False) for lane in request.waiting),
            ),
            ahead=tuple([lane for lane in request.take if lane in ordinary][:places]),
        )

    def say(
        self,
        queue: ProtocolQueueRows,
        placer: str,
        lane: str,
        row: Mapping[str, Any],
        reason: str,
    ) -> None:
        """Write ``reason`` on the line's row by a lease and an uncounted release; an unchanged one is not written.

        ``row`` is what the caller read: a line that has been sent since is left as it is."""
        if row.get("reason", "") != reason and queue.lease(
            lane, placer, send_no=int(row.get("send_no", 0))
        ):
            queue.release(lane, placer, reason, counted=False)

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
