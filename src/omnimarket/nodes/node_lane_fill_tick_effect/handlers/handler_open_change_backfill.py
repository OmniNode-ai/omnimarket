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

from collections import Counter
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from omnimarket.handlers.pr_repair_facts import (
    CLOSED_TICKET_TYPES,
    CRITERION_LINE,
    HELD_CLASSES,
    LANE_PREFIX,
    TICKET_PATTERN,
    repair_lane_name,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_open_change_backfill import (
    ModelOpenChange,
    ModelOpenChangePlan,
    ModelOpenChangePlanRequest,
)
from omnimarket.protocols.protocol_red_answer import RED_ANSWER

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

_PRIORITY = {"urgent": 0, "high": 1, "medium": 2, "low": 3}


class HandlerOpenChangeBackfill:
    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _unanswered_failing_checks(self, record: Mapping[str, Any]) -> tuple[str, ...]:
        """The record's failed checks no later pending run of the same head answers."""
        red_answer = self._container.get_service(RED_ANSWER)
        ci = record.get("ci") or {}
        facts = ci.get("red_facts") or ()
        raw = ci.get("pending_started_at")
        starts = tuple(map(str, raw)) if isinstance(raw, list | tuple) else ()
        return tuple(
            sorted(
                {
                    str(each[0])
                    for each in facts
                    if str(each[1]).lower() != "cancelled"
                    and not red_answer.red_answered_by_later_pending(
                        str(each[3]) if len(each) > 3 else "", starts
                    )
                }
            )
        )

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
            failing = (
                self._unanswered_failing_checks(record)
                if record.get("cls") == "red"
                else ()
            )
            if not conflicting and not failing:
                continue
            if record.get("cls") in HELD_CLASSES:
                skipped["held"] += 1
                continue
            title = str(facts.get("title") or "")
            head_ref = str(facts.get("head_ref") or "")
            named = TICKET_PATTERN.search(title) or TICKET_PATTERN.search(head_ref)
            if not named:
                skipped["no-ticket"] += 1
                continue
            ticket = named.group(0).upper()
            issue = issues.get(ticket)
            if issue is None or str(issue.get("statusType", "")) in CLOSED_TICKET_TYPES:
                skipped["ticket-closed-or-unread"] += 1
                continue
            if str(issue.get("assignee") or "") not in ("", request.operator_assignee):
                skipped["collaborator"] += 1
                continue
            repo, _, number = ref.partition("#")
            head = str(facts.get("head_sha") or "")
            lane = repair_lane_name(repo, number, head)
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
                    for line in CRITERION_LINE.findall(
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
