# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Choose the open red or conflicting pull requests of ours that have no live worker (OMN-28003 AC10).

The floor backfill reads tickets only, so a red or conflicting pull request with no worker gave no line and the queue ran
empty while such changes stayed open. This reads the pull request watcher's records and answers which changes need a
line, delegation and customer work first. A change has a worker when a live CLAIM names its ticket or a waiting line
names it or its ticket; a line already stored for the same head is not stored again. A cancelled check is no failure,
and a draft or a change the watcher reads as held waits on something a worker cannot fix.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from omnimarket.nodes.node_lane_fill_tick_effect.models.model_open_change_backfill import (
    ModelOpenChange,
    ModelOpenChangePlan,
    ModelOpenChangePlanRequest,
)

_TICKET = re.compile(r"(?<![\w-])OMN-\d+", re.IGNORECASE)
_CRITERION_LINE = re.compile(
    r"^[ \t]*[-*][ \t]*\[[ xX]\][ \t]*AC\d+[ \t]*:[ \t]*\S.*$", re.MULTILINE
)
_CLOSED_TYPES = frozenset({"completed", "canceled", "duplicate"})
_PRIORITY = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
_HELD_CLASSES = frozenset({"held-excluded"})
#: The name every line of this source starts with.
LANE_PREFIX = "q-pr-"


def _failing(record: Mapping[str, Any]) -> tuple[str, ...]:
    facts = (record.get("ci") or {}).get("red_facts") or ()
    return tuple(
        sorted({str(each[0]) for each in facts if str(each[1]).lower() != "cancelled"})
    )


def _lane(repo: str, number: str, head: str) -> str:
    return f"{LANE_PREFIX}{repo.lower().replace('_', '-')}-{number}-{head[:8]}"


class HandlerOpenChangeBackfill:
    def handle(self, request: ModelOpenChangePlanRequest) -> ModelOpenChangePlan:
        issues = {str(issue.get("id", "")): issue for issue in request.issues}
        claimed = set(request.claimed_tickets)
        queued = set(request.queued_lanes)
        waiting_changes = set(request.waiting_changes)
        waiting_tickets = set(request.waiting_tickets)
        skipped: Counter[str] = Counter()
        chosen: list[tuple[tuple[int, int, int, str], ModelOpenChange]] = []
        for ref, record in request.changes.items():
            facts = record.get("facts") or {}
            if str(facts.get("state") or "").upper() != "OPEN" or facts.get("draft"):
                continue
            if facts.get("author") != request.operator_login and not facts.get(
                "author_is_bot"
            ):
                continue
            conflicting = (record.get("review") or {}).get("merge_state") == "DIRTY"
            failing = _failing(record) if record.get("cls") == "red" else ()
            if not conflicting and not failing:
                continue
            if record.get("cls") in _HELD_CLASSES:
                skipped["held"] += 1
                continue
            title = str(facts.get("title") or "")
            head_ref = str(facts.get("head_ref") or "")
            named = _TICKET.search(title) or _TICKET.search(head_ref)
            if not named:
                skipped["no-ticket"] += 1
                continue
            ticket = named.group(0).upper()
            issue = issues.get(ticket)
            if issue is None or str(issue.get("statusType", "")) in _CLOSED_TYPES:
                skipped["ticket-closed-or-unread"] += 1
                continue
            if str(issue.get("assignee") or "") not in ("", request.operator_assignee):
                skipped["collaborator"] += 1
                continue
            repo, _, number = ref.partition("#")
            head = str(facts.get("head_sha") or "")
            lane = _lane(repo, number, head)
            if ticket in claimed:
                skipped["claimed"] += 1
                continue
            if lane in queued or ref in waiting_changes or ticket in waiting_tickets:
                skipped["queued"] += 1
                continue
            words = f"{title} {issue.get('title', '')}".lower()
            group = next(
                (
                    position
                    for position, terms in enumerate(request.order_terms)
                    if any(term.lower() in words for term in terms)
                ),
                len(request.order_terms),
            )
            priority = _PRIORITY.get(str(issue.get("priority", "")).lower(), 4)
            change = ModelOpenChange(
                ref=ref,
                repo=repo,
                ticket=ticket,
                title=title,
                head_sha=head,
                head_ref=head_ref,
                base=str(facts.get("base") or ""),
                conflicting=conflicting,
                failing=failing,
                ticket_state=str(issue.get("status", "")),
                criteria=tuple(
                    line.strip()
                    for line in _CRITERION_LINE.findall(
                        str(issue.get("description") or "")
                    )
                ),
                lane=lane,
            )
            chosen.append(((group, priority, -int(number), repo), change))
        return ModelOpenChangePlan(
            candidates=tuple(
                change for _, change in sorted(chosen, key=lambda c: c[0])
            ),
            skipped=dict(skipped),
        )


__all__ = ["LANE_PREFIX", "HandlerOpenChangeBackfill"]
