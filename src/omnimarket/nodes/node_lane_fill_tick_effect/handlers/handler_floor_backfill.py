# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's floor decision: which tickets to hand the queue backfill and whether to alarm (OMN-28003 AC5).

Pure. The facts come from the hourly Linear snapshot and go to the queue backfill compute, which skips a collaborator's
ticket, a ticket with children and one a live CLAIM or a queued line names. A ticket becomes a fact only when it is open
and has an unmet criterion with a falsifier and a site: the ``fix-site:`` its description declares, else one derived from
the files at the base branch (``floor_site``), else it is skipped as needs-site. A ticket a merged change already cites is
marked so the line acknowledges it (OMN-28116 AC8). The alarm is due once for each run of passes under the floor.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.queue_backfill import (
    ModelQueueBackfillRequest,
    ModelTicketFact,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    outruns_lane,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.floor_site import SiteIndex
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorKeptOff,
    ModelFloorPlan,
    ModelFloorPlanRequest,
    ModelFloorSnapshot,
)

KEPT_OFF_OVERLAY = "node_lane_fill_tick_effect_kept_off"

_FIX_SITE = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?fix-site:[ \t]*`?(?P<site>[^@\s`]+@[^:\s`]+:[^\s`]+)`?[ \t]*$",
    re.MULTILINE,
)
#: Checkbox lines only: the brief check compares a quote with these, never with a plain repeat of a criterion.
_CRITERION = re.compile(
    r"^[ \t]*[-*][ \t]*\[(?P<mark>[ xX])\][ \t]*(?P<label>AC\d+)[ \t]*:[ \t]*(?P<text>\S.*)$",
    re.MULTILINE,
)
#: The intake judges the command behind the lower-case marker only, so the marker is read in any case here.
_FALSIFIER = re.compile(r"falsifier:", re.IGNORECASE)
_CLOSED_TYPES = frozenset({"completed", "canceled", "duplicate"})
#: Started work before the sprint's unstarted tickets, both before the backlog.
_TYPE_RANK = {"started": 2, "unstarted": 1}


class HandlerFloorBackfill:
    def handle(self, request: ModelFloorPlanRequest) -> ModelFloorPlan:
        reading = request.reading
        if reading.count >= reading.floor:
            return ModelFloorPlan(passes_under=0)
        passes = request.passes_before + 1
        facts: ModelQueueBackfillRequest | None = None
        skipped: dict[str, int] = {}
        tickets_unread = 0
        detail = ""
        if request.snapshot is not None:
            try:
                kept_off = self._kept_off(request)
            except NodeOverlayError:
                open_count = sum(
                    1
                    for issue in request.snapshot.issues
                    if str(issue.get("statusType", "")) not in _CLOSED_TYPES
                )
                return ModelFloorPlan(
                    passes_under=passes,
                    facts=None,
                    skipped={"kept-off-unread": 1},
                    tickets_unread=open_count,
                    alarm_detail=detail,
                )
            facts, skipped, tickets_unread = self._facts(
                request, request.snapshot, kept_off
            )
        if passes >= request.alarm_after_passes and not request.alarm_delivered:
            detail = (
                f"the lab fill ended {passes} passes under its floor: count={reading.count} "
                f"floor={reading.floor}; unread sources: {'; '.join(request.unread) or 'none'}"
            )
        return ModelFloorPlan(
            passes_under=passes,
            facts=facts,
            skipped=skipped,
            tickets_unread=tickets_unread,
            alarm_detail=detail,
        )

    def _ordered_open(
        self,
        request: ModelFloorPlanRequest,
        snapshot: ModelFloorSnapshot,
        index: SiteIndex,
    ) -> tuple[list[tuple[Mapping[str, Any], bool]], int]:
        """Each open ticket in reading order, and how many stay unread: all of them when time ends before the order is whole."""
        ordered = [
            issue
            for issue in sorted(snapshot.issues, key=_order, reverse=True)
            if str(issue.get("statusType", "")) not in _CLOSED_TYPES
        ]
        result: list[tuple[Mapping[str, Any], bool]] = []
        start = 0
        while start < len(ordered):
            end = start + 1
            rank = _TYPE_RANK.get(str(ordered[start].get("statusType", "")), 0)
            while (
                end < len(ordered)
                and _TYPE_RANK.get(str(ordered[end].get("statusType", "")), 0) == rank
            ):
                end += 1
            unmerged: list[tuple[Mapping[str, Any], bool]] = []
            merged: list[tuple[Mapping[str, Any], bool]] = []
            for issue in ordered[start:end]:
                if request.out_of_time and request.out_of_time():
                    return [], len(ordered)
                entry = (issue, index.merged_change(str(issue.get("id", ""))))
                (merged if entry[1] else unmerged).append(entry)
            for i in range(max(len(unmerged), len(merged))):
                if i < len(unmerged):
                    result.append(unmerged[i])
                if i < len(merged):
                    result.append(merged[i])
            start = end
        return result, 0

    def _kept_off(self, request: ModelFloorPlanRequest) -> ModelFloorKeptOff:
        if request.kept_off is not None:
            return request.kept_off
        return load_store_setting(KEPT_OFF_OVERLAY, ModelFloorKeptOff)

    def _facts(
        self,
        request: ModelFloorPlanRequest,
        snapshot: ModelFloorSnapshot,
        kept_off: ModelFloorKeptOff,
    ) -> tuple[ModelQueueBackfillRequest, dict[str, int], int]:
        skipped: Counter[str] = Counter()
        facts: list[ModelTicketFact] = []
        index = SiteIndex(request.repos)
        shrink_only = {
            f"{repo.repo}@{repo.base}:{path}"
            for repo in request.repos
            for path in repo.baseline
        }
        open_issues, tickets_unread = self._ordered_open(request, snapshot, index)
        for position, (issue, merged_change) in enumerate(open_issues):
            # The best ticket is first, so what was read before the deadline is what is worth storing.
            if request.out_of_time and request.out_of_time():
                tickets_unread = len(open_issues) - position
                break
            ticket_id = str(issue.get("id", ""))
            if ticket_id in kept_off.tickets:
                skipped["kept-off"] += 1
                continue
            description = str(issue.get("description") or "")
            criteria: list[str] = []
            unprovable: list[str] = []
            for m in _CRITERION.finditer(description):
                text = " ".join(m["text"].split())
                if m["mark"] in ("x", "X") or "falsifier:" not in text.lower():
                    continue
                criteria.append(f"{m['label']}: {m['text'].strip()}")
                # An "integrated" criterion is proved after the merge; the intake's rule covers the rest.
                if text.lower().startswith("integrated") or outruns_lane(
                    _FALSIFIER.sub("falsifier:", text)
                ):
                    unprovable.append(m["label"])
            if len(unprovable) == len(criteria):
                skipped["needs-criteria"] += 1
                continue
            ticket, title = str(issue.get("id", "")), str(issue.get("title", ""))
            declared = [
                m["site"]
                for m in _FIX_SITE.finditer(description)
                if not index.absent_at_base(m["site"])
            ]
            # Of several declared sites, one outside every shrink-only baseline is taken first.
            declared.sort(key=lambda each: each in shrink_only)
            site = declared[0] if declared else index.site(ticket, title, description)
            if not site:
                skipped["needs-site"] += 1
                continue
            assignee = str(issue.get("assignee") or "")
            facts.append(
                ModelTicketFact(
                    id=ticket,
                    title=title,
                    state=str(issue.get("status", "")),
                    collaborator=assignee not in ("", snapshot.operator),
                    umbrella=bool(issue.get("children")),
                    repo=site.partition("@")[0],
                    fix_site=site,
                    merged_change=merged_change,
                    criteria=criteria,
                    unprovable=unprovable,
                    ended_jobs=list(request.ended_jobs.get(ticket, ())),
                )
            )
        return (
            ModelQueueBackfillRequest(
                sprint_tickets=facts,
                live_claim_tickets=list(request.reading.claimed_tickets),
                queued_tickets=list(request.queued_tickets),
                read_at=snapshot.read_at,
            ),
            dict(skipped),
            tickets_unread,
        )


def _order(issue: Mapping[str, Any]) -> tuple[int, str]:
    """Sorted in reverse: started, then unstarted, then the rest, newest first within each."""
    kind = str(issue.get("statusType", ""))
    return (_TYPE_RANK.get(kind, 0), str(issue.get("updatedAt", "")))


__all__ = ["HandlerFloorBackfill"]
