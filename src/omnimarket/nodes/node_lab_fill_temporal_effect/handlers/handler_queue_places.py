# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who gets the places of one lane queue plan, and why a line got none (OMN-26962)."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from typing import Any

from omnimarket.models.lane_settlement import ModelOpenClaim
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    named_prs,
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    NO_TICKET,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    HELD_REFUSAL,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_unplaced import (
    ModelLaneQueueUnplaced,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolHoldingLine,
    ProtocolQueueRows,
)

#: The row's reason of a line a plan did not lease because another lane or line holds its ticket or pull request.
HELD_TICKET = "not taken: another lane or line holds its ticket"
HELD_PR = "not taken: a live lane or line holds its pull request"


def held_reason(by_pr: bool, holder: str) -> str:
    """The reason of a line held for its ticket or pull request, naming the lane that holds it when one is known."""
    reason = HELD_PR if by_pr else HELD_TICKET
    return f"{reason}: held by {holder}" if holder else reason


class HandlerQueuePlaces:
    """Group the ranked leases without letting a reservation compete with a higher rank on its host."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR

    def refused_as_held(self, lane: str, row: Mapping[str, Any]) -> tuple[str, ...]:
        """``(lane,)`` when the runner's last answer to it was that another lane holds it, else empty.

        Such a line is sent again, but holds no place: it may be refused again.
        """
        return (lane,) if HELD_REFUSAL.search(str(row.get("reason", ""))) else ()

    def unplaced_p0(
        self,
        queue: ProtocolQueueRows,
        gave_up: Collection[str],
        order: ModelQueuePlaces,
        done: Collection[str],
        over_room: Collection[str],
        *,
        refused: str,
        unsettled: Collection[str],
        held_draft: Collection[str],
        room: int,
        now: datetime,
        owners: Mapping[str, list[str]],
    ) -> tuple[ModelLaneQueueUnplaced, ...]:
        """Each P0 line this plan gave up or did not lease, with why."""
        left = [*(lane for lane in gave_up if queue.is_p0(lane)), *order.marked]
        # A line another lane claimed, or whose pull request merged, is finished rather than left unplaced.
        finished = {*order.take, *done}
        full = len(order.take) - len(over_room) >= room
        return tuple(
            ModelLaneQueueUnplaced(
                lane=lane,
                reason=self.not_taken(
                    queue,
                    lane,
                    refused=refused,
                    unsettled=unsettled,
                    held_draft=held_draft,
                    full=full,
                    room=room,
                    now=now,
                    owners=owners,
                ),
            )
            for lane in left
            if lane not in finished
        )

    def running_holders(
        self, claims: Iterable[ModelOpenClaim], running: Collection[str]
    ) -> dict[str, str]:
        """Each ticket and each pull request (``<repo>#<n>``) a running remote lane's CLAIM names, with that lane.

        The pull requests are read from the CLAIM rows' ``pr=`` cells. Two lanes on one key name the first by name.
        """
        held: dict[str, str] = {}
        for claim in sorted(claims, key=lambda each: each.lane):
            if claim.lane not in running:
                continue
            tickets = (part.strip() for part in claim.ticket.split(","))
            prs = (part.strip() for part in claim.pr.split(","))
            for key in (
                *(t for t in tickets if t not in ("", NO_TICKET) and "#" not in t),
                *(pr.rpartition("/")[2] for pr in prs if "#" in pr),
            ):
                held.setdefault(key, claim.lane)
        return held

    def owners(
        self,
        busy: Iterable[str],
        holders: Mapping[str, str] | None,
        holding: Iterable[ProtocolHoldingLine],
    ) -> dict[str, list[str]]:
        """The tickets and pull requests that are held, each with the lanes that hold it.

        ``busy`` are those the running lanes hold, named by ``holders``; ``holding`` are the lines in flight, each
        holding its ticket and the pull requests it names. A busy key with no holder given stays held and names none.
        """
        named = holders or {}
        owners = {
            key: [named[key]] if key in named else []
            for key in busy
            if key not in ("", NO_TICKET)
        }
        for line in holding:
            keys = (line.ticket, *named_prs(line.pr, line.brief))
            self.take(owners, line.lane, keys)
        return owners

    def take(
        self, owners: dict[str, list[str]], lane: str, keys: Iterable[str]
    ) -> None:
        """``lane`` holds ``keys`` from here on."""
        for key in keys:
            if key not in ("", NO_TICKET):
                owners.setdefault(key, []).append(lane)

    def holder(
        self, owners: Mapping[str, list[str]], lane: str, keys: Iterable[str]
    ) -> str:
        """The first lane other than ``lane`` that holds one of ``keys``; "" when none is known."""
        return next(
            (o for key in sorted(keys) for o in owners.get(key, ()) if o != lane), ""
        )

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
            groups=tuple(
                part
                for group in groups.values()
                for part in self._alone(group, request.extra)
            ),
        )

    def _alone(self, group: list[str], extra: Collection[str]) -> list[tuple[str, ...]]:
        """``group`` in rank order, cut so that each line of ``extra`` is a part of its own."""
        parts: list[list[str]] = []
        shared = False
        for lane in group:
            if lane not in extra and shared:
                parts[-1].append(lane)
            else:
                parts.append([lane])
            shared = lane not in extra
        return [tuple(part) for part in parts]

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
        holder: str = "",
    ) -> bool:
        """Keep or take an eligible lease. Yield an unstarted reservation if it lost its turn."""
        if not busy and not full_reason:
            return resumed or queue.lease(lane, placer)
        reason = held_reason(by_pr, holder) if busy else full_reason
        if resumed:
            queue.release(lane, placer, reason, counted=False, unstarted_only=True)
        else:
            # Clear an expired hold even when the run is full. Do not rewrite an unchanged row.
            previous = row.get("reason", "")
            if not busy:
                if not str(previous).startswith((HELD_PR, HELD_TICKET)):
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
        owners: Mapping[str, list[str]] | None = None,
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
        document = queue.document(lane) or ""
        # A lane line writes its line breaks as a literal ``\\n`` between tab cells; its second cell is the ticket.
        second = second_lane_prs(document.replace("\\n", "\n").replace("\t", "\n"))
        keys = second or document.split("\t")[1:2]
        # A line another lane holds says so, and names it, whether or not the run also filled.
        if holder := self.holder(owners or {}, lane, keys):
            return held_reason(bool(second), holder)
        if full:
            return f"not taken: no room left (room {room})"
        return f"{HELD_PR if second else HELD_TICKET}, or took its lease"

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
