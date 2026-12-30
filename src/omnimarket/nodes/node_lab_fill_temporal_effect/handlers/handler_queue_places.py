# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who gets the places of one lane queue plan, and why a line got none (OMN-26962)."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    named_prs,
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    _OWN_PR_NEW,
    _SITE_LINE,
    _own_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolQueueLine,
    ProtocolQueueRows,
)

#: The row's reason of a line a plan did not lease because another lane or line holds its ticket or pull request.
HELD_TICKET = "not taken: another lane or line holds its ticket"
HELD_PR = "not taken: a live lane or line holds its pull request"
HELD_TASK = "not taken: another line of its task holds it"
#: With ``own-pr=new``, the mark of a second task on a ticket. Only a whole line of the brief's own declares it.
_OTHER_TASK = re.compile(r"(?m)^[ \t]*different-task-from=[\w.-]+(?:,[\w.-]+)*[ \t]*$")


def _declares_own_task(brief: str) -> bool:
    own = _own_lines(brief)
    return bool(_OWN_PR_NEW.search(own) and _OTHER_TASK.search(own))


def _task(ticket: str, brief: str) -> tuple[object, ...]:
    """The task of a line: its ticket with the sites it declares, or with its whole brief when it declares none."""
    sites = sorted(
        {(m["repo"], m["path"]) for m in _SITE_LINE.finditer(_own_lines(brief))}
    )
    return (ticket, *sites) if sites else (ticket, brief)


def _queued_task(document: str) -> tuple[object, ...] | None:
    """The task of a stored queue line; None for one that is not a line. A line writes its breaks as a literal ``\\n``."""
    cells = document.split("\t")
    if len(cells) < 6:
        return None
    return _task(cells[1].strip(), cells[5].replace("\\n", "\n"))


class HandlerQueuePlaces:
    """``places`` of a run go to the oldest free lines not marked P0, ahead of the P0 ones."""

    held_ticket = HELD_TICKET
    held_pr = HELD_PR
    held_task = HELD_TASK
    holds: tuple[str, ...] = (HELD_TICKET, HELD_PR, HELD_TASK)

    def held(
        self,
        queue: ProtocolQueueRows,
        rows: Collection[str],
        line: ProtocolQueueLine,
        holding: Sequence[ProtocolQueueLine],
        busy_tickets: Collection[str],
        busy_prs: Collection[str],
        claimed: Collection[str],
    ) -> str:
        """Why ``line`` is not leased beside ``holding``, the lines leased or on their way, and the running lanes' tickets
        and pull requests; empty when nothing holds it.

        A declared second lane is held by its pull request. A declared second task is held by another line of its task:
        one of ``holding``, or one a lane claimed while a lane still holds the ticket. Every other line is held by its
        ticket.
        """
        if second := second_lane_prs(line.brief):
            prs = set(busy_prs).union(
                *(named_prs(other.pr, other.brief) for other in holding),
                *(second_lane_prs(other.brief) for other in holding),
            )
            return "" if prs.isdisjoint(second) else HELD_PR
        busy = line.ticket in busy_tickets
        if _declares_own_task(line.brief):
            task = _task(line.ticket, line.brief)
            same = any(_task(o.ticket, o.brief) == task for o in holding) or (
                busy
                and any(
                    _queued_task(queue.document(lane) or "") == task
                    for lane in claimed
                    if lane in rows and lane != line.lane
                )
            )
            return HELD_TASK if same else ""
        held = busy or any(other.ticket == line.ticket for other in holding)
        return HELD_TICKET if held and line.ticket not in ("", "-") else ""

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
        """Write ``reason`` on the line's row by a lease and an uncounted release; an unchanged one is not written."""
        if row.get("reason", "") != reason and queue.lease(lane, placer):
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
        if second_lane_prs(brief):
            held = HELD_PR
        else:
            held = HELD_TASK if _declares_own_task(brief) else HELD_TICKET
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


__all__ = ["HELD_PR", "HELD_TASK", "HELD_TICKET", "HandlerQueuePlaces"]
