# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which of our changes stay ready, become drafts or come back (OMN-27100). Pure.

The order is the settings record's classes, highest first, then the oldest change first. A change's class is that of
the nearest ticket on its way up (the ticket it declares, then each parent) that a class names, else the last class.

* Over the limit, the lowest ready changes become drafts.
* With room, the highest waiting drafts come back.
* With no room, a waiting draft takes the place of the lowest ready change of a strictly lower class. Within one class
  a ready change keeps its place, so a run that has started is not thrown away for an older draft.

Never moved: another author's change, a held one, one in a merge queue and one whose ticket was not read. A run near
its end keeps its change ready. A draft without the label was made by a person or a lane and is not touched. A ready
change that may not be moved still takes a place.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from omnimarket.models.goal_scope_admission.declared_ticket import declared_ticket
from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelReadyPlan,
    ModelReadyRow,
    ModelTicketParents,
    ReadyMove,
)

type Rank = tuple[int, datetime, int]


def ticket_of(change: ModelReadyChange) -> str:
    return declared_ticket({"title": change.title, "body": change.body})


def class_index(
    ticket: str, tickets: ModelTicketParents, settings: ModelLandingPriority
) -> int | None:
    """The class of ``ticket``; None when a ticket on its way up was not read or the way is longer than the depth."""
    roots = {t: i for i, c in enumerate(settings.classes) for t in c.tickets}
    last = len(settings.classes) - 1
    seen: set[str] = set()
    node: str | None = ticket or None
    while node is not None and node not in seen:
        if node in roots:
            return roots[node]
        if len(seen) == settings.ticket_max_depth or node not in tickets.parents:
            return None
        seen.add(node)
        node = tickets.parents[node]
    return last


def _near_end(change: ModelReadyChange, settings: ModelLandingPriority) -> bool:
    return (
        change.checks_read
        and change.total_checks > 0
        and change.red_checks == 0
        and change.pending_checks <= settings.near_end_pending
    )


def decide_ready_limit(
    repository: str,
    changes: Iterable[ModelReadyChange],
    tickets: ModelTicketParents,
    settings: ModelLandingPriority,
) -> ModelReadyPlan:
    limit = settings.repositories[repository]
    ours = [c for c in changes if c.author in settings.authors]
    classes = {c.number: class_index(ticket_of(c), tickets, settings) for c in ours}
    moves: dict[int, tuple[ReadyMove, str]] = {}

    def fixed(change: ModelReadyChange) -> str:
        """Why the change may not be moved, or ''."""
        if change.holds:
            return f"held by {', '.join(change.holds)}"
        if change.queued:
            return "in a merge queue"
        if classes[change.number] is None:
            return "ticket not read"
        return ""

    def rank(change: ModelReadyChange) -> Rank:
        index = classes[change.number]
        return (
            len(settings.classes) if index is None else index,
            change.created_at,
            change.number,
        )

    ready = [c for c in ours if not c.draft]
    movable: list[ModelReadyChange] = []
    for change in ready:
        why = fixed(change)
        if why:
            moves[change.number] = ("leave", why)
        elif _near_end(change, settings):
            moves[change.number] = ("keep", "its run is near its end")
        else:
            movable.append(change)
    movable.sort(key=rank)
    waiting: list[ModelReadyChange] = []
    for change in (c for c in ours if c.draft):
        if settings.label not in change.labels:
            continue
        why = fixed(change) or ("conflicts with its base" if change.conflicted else "")
        if why:
            moves[change.number] = ("leave", why)
        else:
            waiting.append(change)
    waiting.sort(key=rank)

    places = len(ready)
    drafts = 0
    while places > limit.ready and movable and drafts < limit.drafts_per_pass:
        moves[movable.pop().number] = ("draft", f"over the limit of {limit.ready}")
        places -= 1
        drafts += 1
    returns = 0
    while waiting and returns < limit.returns_per_pass and places <= limit.ready:
        if places == limit.ready:
            if (
                not movable
                or rank(movable[-1])[0] <= rank(waiting[0])[0]
                or drafts == limit.drafts_per_pass
            ):
                break
            moves[movable.pop().number] = (
                "draft",
                f"gives its place to #{waiting[0].number}, a higher class",
            )
            places -= 1
            drafts += 1
        moves[waiting.pop(0).number] = ("return", "there is room")
        places += 1
        returns += 1
    for change in movable:
        moves[change.number] = (
            ("unlabel", "ready again, the label is stale")
            if settings.label in change.labels
            else ("keep", "inside the limit")
        )
    for change in waiting:
        moves[change.number] = ("wait", "no room yet")

    def class_name(change: ModelReadyChange) -> str | None:
        index = classes[change.number]
        return None if index is None else settings.classes[index].name

    return ModelReadyPlan(
        repository=repository,
        limit=limit.ready,
        ready_before=len(ready),
        ready_after=places,
        rows=tuple(
            ModelReadyRow(
                number=c.number,
                head_sha=c.head_sha,
                priority_class=class_name(c),
                move=moves[c.number][0],
                why=moves[c.number][1],
            )
            for c in sorted((c for c in ours if c.number in moves), key=rank)
        ),
    )


__all__ = ["class_index", "decide_ready_limit", "ticket_of"]
