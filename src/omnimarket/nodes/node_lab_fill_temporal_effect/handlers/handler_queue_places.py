# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who gets the places of one lane queue plan, and why a line got none (OMN-26962)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    named_prs,
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    NO_TICKET,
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
    ModelQueueBook,
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolPendingRows,
    ProtocolQueueLine,
    ProtocolQueueRows,
)

#: The row's reason of a line a plan did not lease because another lane or line holds its ticket or pull request.
HELD_TICKET = "not taken: another lane or line holds its ticket"
HELD_PR = "not taken: a live lane or line holds its pull request"
#: A line that writes to a pull request is not started while the claims cannot be read.
CLAIMS_UNREAD = "not started: the claims could not be read before the start"


class HandlerQueuePlaces:
    """Group the ranked leases without letting a reservation compete with a higher rank on its host."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR

    def holder_of(
        self,
        holders: Mapping[str, ModelPrHolder],
        lane: str,
        pr_cell: str,
        brief: str,
    ) -> tuple[str, str] | None:
        """The pull request and the other lane whose live CLAIM holds the line of ``lane`` back, or None.

        A line that writes is held by any holder. A second lane's line is held by another second lane only, so it
        starts beside the author."""
        second = second_lane_prs(brief)
        for pr in second or self.written(pr_cell, brief):
            holder = holders.get(pr.lower())
            if holder is None:
                continue
            lanes = holder.seconds if second else (*holder.writers, *holder.seconds)
            if other := next((each for each in lanes if each != lane), ""):
                return pr, other
        return None

    def start_guard(
        self, read_holders: Callable[[], Mapping[str, ModelPrHolder]]
    ) -> Callable[[ProtocolQueueLine], str]:
        """Why one line may not start now, else an empty string: a CLAIM may have appeared since the plan."""

        def guard(line: ProtocolQueueLine) -> str:
            if not self.written(line.pr, line.brief) and not second_lane_prs(
                line.brief
            ):
                return ""
            try:
                holders = read_holders()
            except Exception as exc:  # whatever stopped the read, the line waits
                return f"{CLAIMS_UNREAD}: {type(exc).__name__}: {exc}"[:300]
            held = self.holder_of(holders, line.lane, line.pr, line.brief)
            return f"{self.held_pr} ({held[1]} on {held[0]})" if held else ""

        return guard

    def written(self, pr_cell: str, brief: str) -> tuple[str, ...]:
        """The pull requests a line's lane would write to; a read-only line writes to none."""
        return () if is_read_only(brief) else named_prs(pr_cell, brief)

    def book(
        self,
        holding: Iterable[ProtocolQueueLine],
        holders: Mapping[str, ModelPrHolder],
        busy_tickets: Collection[str],
    ) -> ModelQueueBook:
        """The book of a plan: ``holding`` are the lines leased or on their way."""
        book = ModelQueueBook(holders=holders, tickets=set(busy_tickets))
        for line in holding:
            self.took(book, line)
        return book

    def took(self, book: ModelQueueBook, line: ProtocolQueueLine) -> None:
        declared = second_lane_prs(line.brief)
        if line.ticket not in (NO_TICKET, ""):
            book.tickets.add(line.ticket)
        for pr in (*self.written(line.pr, line.brief), *declared):
            book.writing.setdefault(pr.lower(), line.lane)
        for pr in declared:
            book.seconding.setdefault(pr.lower(), line.lane)

    def held(
        self, book: ModelQueueBook, line: ProtocolQueueLine
    ) -> tuple[bool, bool, str]:
        """Whether the line must wait, whether a pull request holds it, and which lane does."""
        second = second_lane_prs(line.brief)
        held_by = self.holder_of(book.holders, line.lane, line.pr, line.brief)
        taken = book.seconding if second else book.writing
        held_by = held_by or next(
            (
                (pr, taken[pr.lower()])
                for pr in second or self.written(line.pr, line.brief)
                if taken.get(pr.lower(), line.lane) != line.lane
            ),
            None,
        )
        if held_by:
            book.pr_held[line.lane] = f"{held_by[0]} held by {held_by[1]}"
            return True, True, f"{held_by[1]} on {held_by[0]}"
        return not second and line.ticket in book.tickets, bool(second), ""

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
        held = f"{HELD_PR} ({holder})" if holder else HELD_PR
        reason = (held if by_pr else HELD_TICKET) if busy else full_reason
        if resumed:
            queue.release(lane, placer, reason, counted=False, unstarted_only=True)
        else:
            # Clear an expired hold even when the run is full. Do not rewrite an unchanged row.
            previous = row.get("reason", "")
            if not busy:
                if previous != HELD_TICKET and not str(previous).startswith(HELD_PR):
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
        if said.startswith(f"{HELD_PR} ("):
            return said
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
