# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's floor decision: which tickets to hand the queue backfill and whether to alarm (OMN-28003 AC5).

Pure. The facts come from the hourly Linear snapshot and go to the queue backfill compute, which skips a collaborator's
ticket, a ticket with children and one a live CLAIM or a queued line names. A ticket becomes a fact only when it is open
and its description declares a ``fix-site:`` and an unmet criterion: the runner refuses a code line without them, and
neither is invented here. The alarm is due once for each run of passes under the floor.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from omnimarket.models.queue_backfill import (
    ModelQueueBackfillRequest,
    ModelTicketFact,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorPlan,
    ModelFloorPlanRequest,
    ModelFloorSnapshot,
)

_FIX_SITE = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?fix-site:[ \t]*`?(?P<site>[^@\s`]+@[^:\s`]+:[^\s`]+)`?[ \t]*$",
    re.MULTILINE,
)
_CRITERION = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?(?:\[(?P<mark>[ xX])\][ \t]*)?(?P<label>AC\d+)[ \t]*:[ \t]*(?P<text>\S.*)$",
    re.MULTILINE,
)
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
        if request.snapshot is not None:
            facts, skipped = self._facts(request, request.snapshot)
        detail = ""
        if passes >= request.alarm_after_passes and not request.alarm_delivered:
            detail = (
                f"the lab fill ended {passes} passes under its floor: count={reading.count} "
                f"floor={reading.floor}; unread sources: {'; '.join(request.unread) or 'none'}"
            )
        return ModelFloorPlan(
            passes_under=passes,
            facts=facts,
            skipped=skipped,
            alarm_detail=detail,
        )

    def _facts(
        self, request: ModelFloorPlanRequest, snapshot: ModelFloorSnapshot
    ) -> tuple[ModelQueueBackfillRequest, dict[str, int]]:
        skipped: Counter[str] = Counter()
        facts: list[ModelTicketFact] = []
        for issue in sorted(snapshot.issues, key=_order, reverse=True):
            if str(issue.get("statusType", "")) in _CLOSED_TYPES:
                continue
            description = str(issue.get("description") or "")
            criteria = [
                f"{m['label']}: {m['text'].strip()}"
                for m in _CRITERION.finditer(description)
                if m["mark"] not in ("x", "X")
            ]
            # An "integrated" criterion is proved after the merge, so a line proves none with only those.
            if all(
                c.split(": ", 1)[1].lower().startswith("integrated") for c in criteria
            ):
                skipped["needs-criteria"] += 1
                continue
            site = _FIX_SITE.search(description)
            if site is None:
                skipped["needs-site"] += 1
                continue
            assignee = str(issue.get("assignee") or "")
            facts.append(
                ModelTicketFact(
                    id=str(issue.get("id", "")),
                    title=str(issue.get("title", "")),
                    state=str(issue.get("status", "")),
                    collaborator=assignee not in ("", snapshot.operator),
                    umbrella=bool(issue.get("children")),
                    repo=site["site"].partition("@")[0],
                    fix_site=site["site"],
                    criteria=criteria,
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
        )


def _order(issue: Mapping[str, Any]) -> tuple[int, str]:
    """Sorted in reverse: started, then unstarted, then the rest, newest first within each."""
    kind = str(issue.get("statusType", ""))
    return (_TYPE_RANK.get(kind, 0), str(issue.get("updatedAt", "")))


__all__ = ["HandlerFloorBackfill"]
