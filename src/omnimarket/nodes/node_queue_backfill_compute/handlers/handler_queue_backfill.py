# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Derive queue lines from live sources when the fill finds its queue empty.

Pure: the effect reads the sources and hands the facts over. Order: beta readiness reds
(goal rank first), stalled or dropped tracker rows with no open PR, open sprint tickets, unmechanized rulings with a pending ticket, and
exception classes seen twice with no mechanize lane. A Done or Canceled ticket, a
collaborator's ticket, an umbrella and any ticket a live CLAIM holds are skipped. An
unread source prints a typed unread line and never QUEUE-EMPTY.
"""

from __future__ import annotations

import re
from collections.abc import Collection

from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
    ModelQueueBackfillResult,
    ModelQueueLine,
    ModelSkipped,
    ModelTicketFact,
    ModelTrackerRow,
)

NO_TICKET = "NONE"
TRACKER_LABELS = frozenset({"STALLED", "DROPPED"})
CLOSED_STATES = frozenset({"done", "canceled", "cancelled", "duplicate"})
TICKET_FEED_SOURCES = frozenset({"ticket-feed", "sprint-feed"})


_LABELLED = re.compile(r"^(AC\d+):\s*(.*)$")


def proves_line(criteria: list[str], unprovable: Collection[str] = ()) -> str:
    """``proves: AC1, AC2``: every quoted label not integrated and not in ``unprovable``, else empty."""
    labels: list[str] = []
    for c in criteria:
        m = _LABELLED.match(_clean(c))
        if m and m[1] not in unprovable and not m[2].lower().startswith("integrated"):
            labels.append(m[1])
    return f"proves: {', '.join(labels)}" if labels else ""


def _clean(text: str) -> str:
    return " ".join(text.split())


def _lane(source: str, key: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in key.lower()).strip("-")
    return f"q-{source}-{slug}"


def _brief(request: ModelQueueBackfillRequest, text: str) -> list[str]:
    read = [f"Read at: {request.read_at}"] if request.read_at else []
    return [*read, text]


def _site_brief(
    request: ModelQueueBackfillRequest, text: str, fact: ModelTicketFact
) -> list[str]:
    return [
        *_brief(request, text),
        f"fix-site: {_clean(fact.fix_site)}",
        f"ticket-criteria: {fact.id}",
        *(f"> {_clean(c)}" for c in fact.criteria if _clean(c)),
        proves_line(fact.criteria, fact.unprovable),
        *([f"ticket-state-ack={fact.id}:merged"] if fact.merged_change else []),
    ]


def _reading_brief(
    request: ModelQueueBackfillRequest, text: str, row: ModelTrackerRow
) -> list[str]:
    fact = row.ticket
    return [
        "kind: analysis",
        f"proves: {fact.id} {_clean(row.next_step) or 'the next step of the row'} "
        "read on the running system",
        *_brief(request, text),
        f"ticket-criteria: {fact.id}",
        *(f"> {_clean(c)}" for c in fact.criteria if _clean(c)),
        "Task: the row's pull requests are merged or closed; take the row's next step "
        "as the reading owed on the running system. Answer it in the TERMINAL text. "
        "No fix-site and no pull request.",
    ]


class HandlerQueueBackfill:
    def handle(self, request: ModelQueueBackfillRequest) -> ModelQueueBackfillResult:
        lines: list[ModelQueueLine] = []
        skipped: list[ModelSkipped] = []
        claimed = set(request.live_claim_tickets)
        queued = set(request.queued_tickets)
        seen: set[str] = set()

        def admit(fact: ModelTicketFact, row_id: str = "") -> bool:
            reason = None
            state = fact.state.strip().lower()
            if state in CLOSED_STATES:
                reason = "done" if state == "done" else "canceled"
            elif fact.collaborator:
                reason = "collaborator"
            elif fact.umbrella:
                reason = "umbrella"
            elif fact.id in claimed:
                reason = "live-claim"
            elif fact.id in queued:
                reason = "already-queued"
            elif fact.id in seen:
                reason = "duplicate"
            if reason is not None:
                skipped.append(
                    ModelSkipped(ticket=fact.id, reason=reason, row_id=row_id)
                )
                return False
            seen.add(fact.id)
            return True

        for red in sorted(
            request.readiness_reds,
            key=lambda r: (r.goal_rank, r.criterion, r.environment),
        ):
            where = f"beta readiness red {red.criterion} in {red.environment}"
            if red.ticket is None:
                lines.append(
                    ModelQueueLine(
                        lane=_lane("readiness", f"{red.criterion}-{red.environment}"),
                        source="readiness",
                        ticket=NO_TICKET,
                        text=f"{where}: needs-ticket, the orchestrator maps it to an open ticket",
                    )
                )
            elif admit(red.ticket):
                lines.append(
                    ModelQueueLine(
                        lane=_lane("readiness", red.ticket.id),
                        source="readiness",
                        ticket=red.ticket.id,
                        text=_clean(
                            f"{where}: turn it green under {red.ticket.id} {red.ticket.title}"
                        ),
                    )
                )

        printed: list[str] = []
        printed_rows: set[str] = set()
        for row in request.tracker_rows:
            if row.label.strip().upper() not in TRACKER_LABELS:
                continue
            if row.has_open_pr or row.mac_only:
                skipped.append(
                    ModelSkipped(
                        ticket=row.ticket.id,
                        reason="has-open-pr" if row.has_open_pr else "mac-only",
                        row_id=row.row_id,
                    )
                )
                continue
            state = row.ticket.state.strip()
            if state.lower() in CLOSED_STATES:
                if row.row_id not in printed_rows:
                    printed_rows.add(row.row_id)
                    printed.append(f"CLOSE-ROW {row.row_id} {row.ticket.id} {state}")
                continue
            if row.ticket.umbrella:
                if row.row_id not in printed_rows:
                    printed_rows.add(row.row_id)
                    printed.append(f"NEEDS-CHILD-TICKET {row.row_id} {row.area}")
                continue
            # A claimed or queued ticket is reported as such, whatever its fact holds.
            hold = "live-claim" if row.ticket.id in claimed else None
            hold = hold or ("already-queued" if row.ticket.id in queued else None)
            if hold is not None:
                skipped.append(
                    ModelSkipped(ticket=row.ticket.id, reason=hold, row_id=row.row_id)
                )
                continue
            if row.prs_terminal and row.reading_answer == "done":
                if row.row_id not in printed_rows:
                    printed_rows.add(row.row_id)
                    printed.append(
                        f"CLOSE-ROW {row.row_id} {row.ticket.id} read-answered"
                    )
                continue
            if (
                row.prs_terminal
                and row.reading_answer == "blocked"
                and not row.merged_since_answer
            ):
                skipped.append(
                    ModelSkipped(
                        ticket=row.ticket.id,
                        reason="read-blocked",
                        row_id=row.row_id,
                    )
                )
                continue
            if not proves_line(row.ticket.criteria, row.ticket.unprovable):
                skipped.append(
                    ModelSkipped(
                        ticket=row.ticket.id,
                        reason="needs-proves",
                        row_id=row.row_id,
                    )
                )
                continue
            if not row.prs_terminal and not row.ticket.fix_site.strip():
                skipped.append(
                    ModelSkipped(
                        ticket=row.ticket.id, reason="NEEDS-SITE", row_id=row.row_id
                    )
                )
                continue
            if admit(row.ticket, row.row_id):
                text = _clean(
                    f"tracker row {row.row_id} reads {row.label.strip().upper()} "
                    f"with no owner and no queue line: {row.next_step}"
                )
                if row.prs_terminal:
                    brief = _reading_brief(request, text, row)
                else:
                    brief = _site_brief(request, text, row.ticket)
                lines.append(
                    ModelQueueLine(
                        lane=_lane("tracker", row.ticket.id),
                        source="tracker",
                        ticket=row.ticket.id,
                        text=text,
                        repo=row.ticket.repo.strip() or "-",
                        brief=brief,
                    )
                )

        for t in request.sprint_tickets:
            if admit(t):
                text = _clean(f"open sprint ticket {t.id}: {t.title}")
                # A ticket that declares its site and an unmet criterion gives a line the runner takes (OMN-28003).
                declared = bool(
                    t.fix_site.strip() and proves_line(t.criteria, t.unprovable)
                )
                lines.append(
                    ModelQueueLine(
                        lane=_lane("sprint", t.id),
                        source="sprint",
                        ticket=t.id,
                        text=text,
                        repo=(t.repo.strip() or "-") if declared else "-",
                        brief=_site_brief(request, text, t) if declared else [],
                    )
                )

        for r in request.rulings:
            if r.pending_ticket is None:
                skipped.append(ModelSkipped(ticket=r.ts, reason="no-pending-ticket"))
                continue
            if not admit(r.pending_ticket):
                continue
            if r.merged_pr:
                what = (
                    f"merged PR {r.merged_pr} exists: queue the link or wiring fix "
                    "(CORRECTION row with mechanism=, wire the gate)"
                )
            else:
                what = "build the mechanism and link it with a CORRECTION row carrying mechanism="
            lines.append(
                ModelQueueLine(
                    lane=_lane("ruling", r.pending_ticket.id),
                    source="ruling",
                    ticket=r.pending_ticket.id,
                    text=_clean(
                        f"unmechanized ruling {r.ts} under {r.pending_ticket.id}: {what}"
                    ),
                )
            )

        for c in request.exception_classes:
            if c.seen >= 2 and not c.has_mechanize_lane:
                lines.append(
                    ModelQueueLine(
                        lane=_lane("exception", c.name),
                        source="exception",
                        ticket=NO_TICKET,
                        text=_clean(
                            f"exception class {c.name} seen {c.seen} times with no mechanize lane: build one"
                        ),
                    )
                )

        unread: list[str] = []
        for u in request.unread_sources:
            if u.source in TICKET_FEED_SOURCES:
                unread.append(f"TICKET-FEED-UNREAD reason={u.reason}")
            else:
                unread.append(f"SOURCE-UNREAD source={u.source} reason={u.reason}")

        lines = [
            line
            if line.brief
            else line.model_copy(update={"brief": _brief(request, line.text)})
            for line in lines
        ]
        empty = "QUEUE-EMPTY" if not lines and not unread else None
        return ModelQueueBackfillResult(
            lines=lines,
            skipped=skipped,
            unread_lines=unread,
            printed_lines=printed,
            queue_empty_line=empty,
        )
