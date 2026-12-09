# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's decision: a merged pull request that names the ticket closes it (OMN-25856).

RULING 2026-12-08T22:26:58Z: the closer authored and verified a check per acceptance criterion
and closed nothing in 350 runs. It now only looks at the number or the ticket on the pull
request. A ticket is closed when a merged PR names it (the OMN id in the PR subject or the PR's
head branch), read from the canonical clones' merge history and the PR watcher state, never
GitHub search. Two exceptions stay open: an epic or umbrella (child tickets, or ``issue_class``
epic) and a ticket that still has an open PR naming it. The acceptance-criteria boxes become
``criteria_report`` on the closed ticket, never a gate. Pure rules; nothing here reads anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    open_prs,
)

# Branch names spell the id in lower case with or without the hyphen (omn-20655-x, omn20655).
_LOOSE_ID = re.compile(r"(?i)\bomn-?(\d+)")
_EVIDENCE_PREFIX = "evidence("
_BOX = re.compile(r"\s*- \[([ xX])\]")
_CLOSED_STATES = frozenset({"completed", "canceled"})
_EPIC_CLASSES = frozenset({"epic", "umbrella"})

DECISION_CLOSE = "close"
DECISION_KEEP_OPEN = "keep_open"


@dataclass(frozen=True)
class TicketFacts:
    state: str
    child_count: int
    issue_class: str


@dataclass(frozen=True)
class Verdict:
    ticket: str
    decision: str
    exception: (
        str  # empty when closing; else epic, open-pr, no-merged-pr, already-closed
    )
    merged: tuple[str, ...]
    open: tuple[str, ...]


def merged_from_watcher(state: Mapping[str, Any]) -> dict[str, list[str]]:
    """Ticket id -> ``<repo>#<n>`` for each MERGED PR whose title or head branch names it."""
    out: dict[str, list[str]] = {}
    for record in (state.get("prs") or {}).values():
        facts = record.get("facts") if isinstance(record, Mapping) else None
        if not isinstance(facts, Mapping) or facts.get("state") != "MERGED":
            continue
        title = str(facts.get("title") or "")
        if title.startswith(_EVIDENCE_PREFIX):
            continue
        text = f"{title} {facts.get('head_ref') or ''}"
        for number in dict.fromkeys(_LOOSE_ID.findall(text)):
            out.setdefault(f"OMN-{int(number)}", []).append(
                f"{facts.get('repo')}#{facts.get('number')}"
            )
    return out


def is_epic(facts: TicketFacts) -> bool:
    return facts.child_count > 0 or facts.issue_class.lower() in _EPIC_CLASSES


def decide(
    ticket: str,
    merged: Mapping[str, Sequence[str]],
    opened: Mapping[str, Sequence[str]],
    facts: TicketFacts,
) -> Verdict:
    """Close when a merged PR names the ticket, unless an exception keeps it open."""
    landed = tuple(sorted(set(merged.get(ticket, ()))))
    pending = tuple(sorted(set(opened.get(ticket, ()))))

    def verdict(decision: str, exception: str) -> Verdict:
        return Verdict(ticket, decision, exception, landed, pending)

    if facts.state in _CLOSED_STATES:
        return verdict(DECISION_KEEP_OPEN, "already-closed")
    if not landed:
        return verdict(DECISION_KEEP_OPEN, "no-merged-pr")
    if is_epic(facts):
        return verdict(DECISION_KEEP_OPEN, "epic")
    if pending:
        return verdict(DECISION_KEEP_OPEN, "open-pr")
    return verdict(DECISION_CLOSE, "")


def criteria_report(lines: Iterable[str]) -> dict[str, Any]:
    """The acceptance-criteria boxes of a closed ticket: reported, never gating."""
    boxes = [ln.strip() for ln in lines if _BOX.match(ln)]
    unmet = [b for b in boxes if b.startswith("- [ ]")]
    return {"met": len(boxes) - len(unmet), "unmet": len(unmet), "unmet_labels": unmet}


__all__ = [
    "DECISION_CLOSE",
    "DECISION_KEEP_OPEN",
    "TicketFacts",
    "Verdict",
    "criteria_report",
    "decide",
    "is_epic",
    "merged_from_watcher",
    "open_prs",
]
