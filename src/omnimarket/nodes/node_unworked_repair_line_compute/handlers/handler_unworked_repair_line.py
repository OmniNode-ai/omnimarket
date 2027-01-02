# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Choose the repair lines for handed-off changes the landing controller says nobody works (OMN-28126 AC8).

The controller's notice is a ledger MSG with ``gate=UNWORKED``, and it makes no queue line. This reads those rows and
answers which changes need one. The newest notice of a change decides. A reason outside the contract's list gives no
line (a paused goal is one), nor does a draft or a change the watcher reads as held, a notice whose head has moved, a
change with no failed check and no conflict, or a change and head the queue already names.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from omnimarket.handlers.pr_repair_facts import (
    CLOSED_TICKET_TYPES,
    CRITERION_LINE,
    HELD_CLASSES,
    TICKET_PATTERN,
    repair_lane_name,
)
from omnimarket.models.unworked_repair import (
    ModelUnworkedRepair,
    ModelUnworkedRepairPlan,
    ModelUnworkedRepairPlanRequest,
    ModelUnworkedRepairSettings,
)
from omnimarket.protocols.protocol_red_answer import RED_ANSWER

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


def _notices(
    rows: tuple[str, ...], settings: ModelUnworkedRepairSettings
) -> list[tuple[str, dict[str, str]]]:
    """``(stamp, cells)`` of the newest notice of each pull request, oldest first."""
    newest: dict[str, tuple[str, dict[str, str]]] = {}
    for row in rows:
        parts = row.split(" | ")
        if len(parts) < 3 or parts[1].strip() != "MSG":
            continue
        cells = dict(p.split("=", 1) for p in parts[2:] if "=" in p)
        if (
            cells.get("from") != settings.notice_sender
            or cells.get("gate") != settings.notice_gate
            or not all(cells.get(k) for k in ("pr", "head", "reason"))
        ):
            continue
        stamp = parts[0].strip()
        ref = cells["pr"].split("/")[-1]
        if ref not in newest or newest[ref][0] <= stamp:
            newest[ref] = (stamp, {**cells, "pr": ref})
    return sorted(newest.values(), key=lambda n: (n[0], n[1]["pr"]))


class HandlerUnworkedRepairLine:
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

    def handle(
        self, request: ModelUnworkedRepairPlanRequest
    ) -> ModelUnworkedRepairPlan:
        settings = request.settings
        issues = {str(issue.get("id", "")): issue for issue in request.issues}
        skipped: Counter[str] = Counter()
        repairs: list[ModelUnworkedRepair] = []
        for _, cells in _notices(request.notices, settings):
            ref, head, reason = cells["pr"], cells["head"], cells["reason"]
            if reason not in settings.reasons:
                skipped[f"reason-{reason}"] += 1
                continue
            record = request.changes.get(ref) or {}
            facts = record.get("facts") or {}
            if str(facts.get("state") or "").upper() != "OPEN":
                skipped["not-open-or-unread"] += 1
                continue
            if facts.get("draft"):
                skipped["draft"] += 1
                continue
            if record.get("cls") in HELD_CLASSES:
                skipped["held"] += 1
                continue
            if facts.get("author") != request.operator_login and not facts.get(
                "author_is_bot"
            ):
                skipped["not-ours"] += 1
                continue
            if str(facts.get("head_sha") or "") != head:
                skipped["head-moved"] += 1
                continue
            conflicting = (
                reason == settings.conflict_reason
                or (record.get("review") or {}).get("merge_state") == "DIRTY"
            )
            failing = self._unanswered_failing_checks(record)
            if not conflicting and not failing:
                skipped["no-refusing-check"] += 1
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
            lane = repair_lane_name(repo, number, head)
            if ticket in request.claimed_tickets:
                skipped["claimed"] += 1
                continue
            if lane in request.queued_lanes or ref in request.waiting_changes:
                skipped["queued"] += 1
                continue
            repairs.append(
                ModelUnworkedRepair(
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
                    reason=reason,
                    handoff_lane=cells.get("handoff-lane", ""),
                )
            )
        return ModelUnworkedRepairPlan(repairs=tuple(repairs), skipped=dict(skipped))


__all__ = ["HandlerUnworkedRepairLine"]
