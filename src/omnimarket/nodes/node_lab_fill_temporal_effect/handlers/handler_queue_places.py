# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who gets the places of one lane queue plan, and why a line got none (OMN-26962)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection, Iterable, Mapping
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
    CLAIM_HELD,
    ModelResendRuling,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    is_read_only,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolHoldingLine,
    ProtocolPendingRows,
    ProtocolQueueRows,
)

#: The row's reason of a line a plan did not lease because another lane or line holds its ticket or pull request.
HELD_TICKET = "not taken: another lane or line holds its ticket"
HELD_PR = "not taken: a live lane or line holds its pull request"
#: The mark of the key that a second lane of a pull request holds, and another second lane waits for.
SECOND = "second:"
#: A line that writes to a pull request is not started while the claims cannot be read.
CLAIMS_UNREAD = "not started: the claims could not be read before the start"


def held_reason(by_pr: bool, holder: str) -> str:
    """The reason of a line held for its ticket or pull request, naming the lane that holds it when one is known."""
    reason = HELD_PR if by_pr else HELD_TICKET
    return f"{reason}: held by {holder}" if holder else reason


class HandlerQueuePlaces:
    """Group the ranked leases without letting a reservation compete with a higher rank on its host."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR

    def running_holders(
        self, claims: Iterable[ModelOpenClaim], running: Collection[str]
    ) -> dict[str, str]:
        """Each ticket a running remote lane's CLAIM names, with that lane; two lanes on one ticket name the first by name.

        The pull requests of a CLAIM are read by ``HandlerPrHolders``, which knows what each lane does with them.
        """
        held: dict[str, str] = {}
        for claim in sorted(claims, key=lambda each: each.lane):
            if claim.lane not in running:
                continue
            for ticket in (part.strip() for part in claim.ticket.split(",")):
                if ticket not in ("", NO_TICKET) and "#" not in ticket:
                    held.setdefault(ticket, claim.lane)
        return held

    def owners(
        self,
        busy: Iterable[str],
        holders: Mapping[str, str] | None,
        holding: Iterable[ProtocolHoldingLine],
        pr_holders: Mapping[str, ModelPrHolder] | None = None,
    ) -> dict[str, list[str]]:
        """The tickets and pull requests that are held, each with the lanes that hold it.

        ``busy`` are the tickets the running lanes hold, named by ``holders``; a busy ticket with no holder given stays
        held and names none. ``pr_holders`` are the live CLAIMs on pull requests, and ``holding`` the lines in flight.
        A pull request's own key holds a line that writes to it; its ``SECOND`` key holds another second lane.
        """
        named = holders or {}
        owners = {
            key: [named[key]] if key in named else []
            for key in busy
            if key not in ("", NO_TICKET)
        }
        for pr, holder in (pr_holders or {}).items():
            for key, lanes in (
                (pr, (*holder.writers, *holder.seconds)),
                (SECOND + pr, (*holder.seconds, *holder.readers)),
            ):
                if lanes:
                    owners.setdefault(key, []).extend(lanes)
        for line in holding:
            self.take(owners, line)
        return owners

    def take(self, owners: dict[str, list[str]], line: ProtocolHoldingLine) -> None:
        """``line``'s lane holds its ticket, the pull requests it writes to and those it is the second lane of."""
        second = tuple(pr.lower() for pr in second_lane_prs(line.brief))
        written = tuple(pr.lower() for pr in self.written(line.pr, line.brief))
        keys = (
            line.ticket,
            *written,
            *(() if is_read_only(line.brief) else second),
            *(SECOND + pr for pr in second),
        )
        for key in dict.fromkeys(keys):
            if key not in ("", NO_TICKET):
                owners.setdefault(key, []).append(line.lane)

    def held(
        self,
        owners: Mapping[str, list[str]],
        lane: str,
        ticket: str,
        pr_cell: str,
        brief: str,
    ) -> tuple[bool, bool, str, str]:
        """Whether the line must wait, whether a pull request is why, which other lane holds it, and that request.

        A line that writes is held by any writer of its pull request and by its ticket. A second lane's line is held by
        another second lane only, so it starts beside the author. A lane's own CLAIM never holds its pull request.
        """
        second = second_lane_prs(brief)
        for pr in second or self.written(pr_cell, brief):
            key = (SECOND if second else "") + pr.lower()
            if other := self.holder(owners, lane, (key,)):
                return True, True, other, pr
        if second or ticket not in owners:
            return False, bool(second), "", ""
        return True, False, self.holder(owners, lane, (ticket,)), ""

    def holder(
        self, owners: Mapping[str, list[str]], lane: str, keys: Iterable[str]
    ) -> str:
        """The first lane other than ``lane`` that holds one of ``keys``; "" when none is known."""
        return next(
            (o for key in sorted(keys) for o in owners.get(key, ()) if o != lane), ""
        )

    def start_guard(
        self,
        read_holders: Callable[[], Mapping[str, ModelPrHolder]],
        then: Callable[[Any, datetime], ModelResendRuling | None] | None = None,
    ) -> Callable[[ProtocolHoldingLine, datetime], ModelResendRuling | None]:
        """What is asked of a line before its start: a CLAIM may have appeared since the plan.

        A line nobody holds is then asked ``then``, when one is given."""

        def claimed(line: ProtocolHoldingLine) -> str:
            if not self.written(line.pr, line.brief) and not second_lane_prs(
                line.brief
            ):
                return ""
            try:
                holders = read_holders()
            except Exception as exc:  # whatever stopped the read, the line waits
                return f"{CLAIMS_UNREAD}: {type(exc).__name__}: {exc}"[:300]
            owners = self.owners((), None, (), holders)
            busy, _, other, pr = self.held(
                owners, line.lane, NO_TICKET, line.pr, line.brief
            )
            return f"{held_reason(True, other)} on {pr}" if busy else ""

        def guard(
            line: ProtocolHoldingLine, start_by: datetime
        ) -> ModelResendRuling | None:
            if why := claimed(line):
                return ModelResendRuling(outcome=CLAIM_HELD, reason=why)
            return then(line, start_by) if then else None

        return guard

    def written(self, pr_cell: str, brief: str) -> tuple[str, ...]:
        """The pull requests a line's lane would write to; a read-only line writes to none."""
        return () if is_read_only(brief) else named_prs(pr_cell, brief)

    def p0_waiting(self, queue: ProtocolPendingRows) -> tuple[str, ...]:
        """The P0 lines waiting, for a pass that refused; a store that cannot be read is named on stderr instead."""
        try:
            return tuple(lane for lane in queue.pending() if queue.is_p0(lane))
        except (
            Exception
        ) as exc:  # the pass is already refusing; its own refusal must still be printed
            sys.stderr.write(f"lane-queue P0-UNREAD {type(exc).__name__}: {exc}\n")
            return ()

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
        # A lane line writes its line breaks as a literal ``\\n`` between tab cells.
        cells = [*document.split("\t"), "", "", "", "", "", ""]
        brief = cells[5].replace("\\n", "\n")
        second = second_lane_prs(brief)
        # A line another lane holds says so, and names it, whether or not the run also filled.
        _, by_pr, holder, _ = self.held(owners or {}, lane, cells[1], cells[4], brief)
        if holder:
            return held_reason(by_pr, holder)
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
