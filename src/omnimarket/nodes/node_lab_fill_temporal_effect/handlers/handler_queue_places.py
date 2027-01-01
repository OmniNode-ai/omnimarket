# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who gets the places of one lane queue plan, and why a line got none (OMN-26962)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime
from typing import Any

from omnimarket.handlers.pr_repair_facts import LANE_PREFIX
from omnimarket.models.lane_settlement import ModelOpenClaim
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    named_prs,
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    COLUMNS,
    NO_TICKET,
    LaneQueueError,
    parse_line,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    NO_HOST,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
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
#: How a row's reason starts after a host refused to start its line: no host took it, or a host refused it after.
REFUSED_START = (NO_HOST, "host-state: ")


def held_reason(by_pr: bool, holder: str) -> str:
    """The reason of a line held for its ticket or pull request, naming the lane that holds it when one is known."""
    reason = HELD_PR if by_pr else HELD_TICKET
    return f"{reason}: held by {holder}" if holder else reason


class HandlerQueuePlaces:
    """Group the ranked leases without letting a reservation compete with a higher rank on its host."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR

    def waiting(
        self,
        queue: ProtocolQueueRows,
        rows: Mapping[str, Mapping[str, Any]],
        pool_host: str,
    ) -> dict[str, int | None]:
        """The waiting lines by rank. A line a host refused to start is first stored with no host pin (OMN-24873).

        A brief's own ``Required host:`` line still holds: the runner reads it.
        """
        at = COLUMNS.index("host")
        for lane, row in rows.items():
            if not str(row.get("reason", "")).startswith(REFUSED_START):
                continue
            cells = (queue.document(lane) or "").split("\t")
            if len(cells) > at and cells[at] != pool_host:
                cells[at] = pool_host
                queue.put_document(lane, "\t".join(cells))
        return queue.pending_ranks(rows)

    def repairs_draft(
        self, queue: ProtocolQueueRows, lane: str, draft_pr: Callable[[str], bool]
    ) -> bool:
        """Whether ``lane`` is a repair line of a change that is a draft now. A repair line is made only for a change
        that is not a draft, so its red checks were read before the change was held. A line that no longer parses is not
        one: the intake refusal handles it."""
        document = queue.document(lane)
        if not lane.startswith(LANE_PREFIX) or document is None:
            return False
        try:
            line = parse_line(document, umbrella_tickets=queue.umbrella_tickets)
        except LaneQueueError:
            return False
        return any(draft_pr(pr) for pr in named_prs(line.pr, line.brief))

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
