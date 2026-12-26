# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rule that keeps a lab-fill lane off a ticket whose work is already built (OMN-23376): pure, shared by the dispatch
plan and the send gate so the two cannot disagree.

A ticket goes to the closer, and is not dispatched, when a merged change names it, or when a lane reported it already built and
its falsifiers passed. A lane of a kind that works on one named pull request, and the fill's own diagnose lane, is never stopped
by a merge. The facts come in as arguments; nothing here reads a file, a clone, the network or the clock.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

from omnimarket.models.lab_fill.model_lab_fill_closer import (
    EnumLabFillCloserReason,
    ModelLabFillBuiltReport,
    ModelLabFillCloserRoute,
    ModelLabFillTerminalRow,
)

CLOSER_NODE = "node_dod_closeout_sweep_compute"
# A lane of these kinds acts on one named pull request or is the fill's own, so a merge naming its ticket does not stop it.
CLOSER_EXEMPT_KINDS: tuple[str, ...] = ("pr-red", "pr-stalled", "pr-land", "diagnose")
# The fill's DoD-verify lane exists only for a ticket whose implementation merged, so it is always the closer's work now.
DOD_VERIFY_KIND = "dod-verify"
# The TERMINAL outcomes a lane writes when it found the ticket's work already built.
BUILT_OUTCOMES = frozenset({"skipped-already-built", "already-built"})
_TICKET = re.compile(r"OMN-[0-9]+")
_NUMBERED_SQUASH = re.compile(r"\(#([0-9]+)\)\s*$")
# A brief line recording that the repository change which cleared a refusing hook merged: "Gate cleared: <hook id> <repo>#<n>".
_GATE_CLEARED = re.compile(r"^Gate cleared:\s*(\S+)\s+(\S+#[0-9]+)\s*$", re.MULTILINE)
BLOCKED_OUTCOME = "blocked"


def built_reports_from_ledger(
    lines: Iterable[str],
) -> tuple[ModelLabFillBuiltReport, ...]:
    """The already-built TERMINALs among the ledger rows, oldest first; falsifiers pass only on a ``falsifiers=pass`` cell."""
    reports: list[ModelLabFillBuiltReport] = []
    for line in lines:
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 3 or cells[1] != "TERMINAL":
            continue
        values = dict(cell.split("=", 1) for cell in cells[2:] if "=" in cell)
        if values.get("outcome", "").lower() not in BUILT_OUTCOMES:
            continue
        tickets = sorted(set(_TICKET.findall(values.get("ticket", ""))))
        lane = values.get("lane", "")
        text = values.get("evidence") or (
            cells[-1] if cells[-1] and "=" not in cells[-1] else ""
        )
        reports.extend(
            ModelLabFillBuiltReport(
                ticket=ticket,
                lane=lane,
                reported_at=cells[0],
                falsifiers_passed=values.get("falsifiers", "").lower() == "pass",
                evidence=text[:400],
            )
            for ticket in tickets
        )
    return tuple(sorted(reports, key=lambda r: (r.reported_at, r.ticket)))


def terminal_rows_from_ledger(
    lines: Iterable[str],
) -> tuple[ModelLabFillTerminalRow, ...]:
    """Every TERMINAL among the ledger rows, one per ticket its ticket cell names, oldest first (OMN-27371).

    The blocker is the ``blocker=`` cell; a row without one carries an empty blocker."""
    rows: list[ModelLabFillTerminalRow] = []
    for line in lines:
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 3 or cells[1] != "TERMINAL":
            continue
        values = dict(cell.split("=", 1) for cell in cells[2:] if "=" in cell)
        rows.extend(
            ModelLabFillTerminalRow(
                ticket=ticket,
                lane=values.get("lane", ""),
                at=cells[0],
                outcome=values.get("outcome", "").lower(),
                blocker=values.get("blocker", ""),
            )
            for ticket in sorted(set(_TICKET.findall(values.get("ticket", ""))))
        )
    return tuple(sorted(rows, key=lambda r: (r.at, r.ticket)))


def ended_lanes_from_ledger(lines: Iterable[str], ticket: str) -> tuple[str, ...]:
    """The lanes whose newest CLAIM or TERMINAL row on the ticket is a TERMINAL (OMN-27768).

    A lane that claimed again after an earlier TERMINAL is live, not ended."""
    newest: dict[str, tuple[str, str]] = {}
    for line in lines:
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 3 or cells[1] not in ("CLAIM", "TERMINAL"):
            continue
        values = dict(cell.split("=", 1) for cell in cells[2:] if "=" in cell)
        lane = values.get("lane", "")
        if not lane or ticket not in _TICKET.findall(values.get("ticket", "")):
            continue
        if lane not in newest or cells[0] >= newest[lane][0]:
            newest[lane] = (cells[0], cells[1])
    return tuple(sorted(n for n, (_, kind) in newest.items() if kind == "TERMINAL"))


def cleared_prs(brief: str) -> tuple[str, ...]:
    """The pull requests (``repo#number``) the brief's ``Gate cleared:`` lines name."""
    return tuple(sorted({m[2] for m in _GATE_CLEARED.finditer(brief)}))


def _names_hook(text: str, hook: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(hook)}(?![\w-])", text) is not None


def gate_blocked(
    rows: Sequence[ModelLabFillTerminalRow],
    hook_ids: Iterable[str],
    brief: str,
    merged_prs: Iterable[str],
    merged_at: Mapping[str, str],
) -> tuple[str, str] | None:
    """The hook and blocker text that refuse a re-send, or None when the line may go (OMN-27371).

    ``rows`` are one ticket's TERMINAL rows. A re-send is refused when the newest ended blocked and its blocker names a
    hook id of the line's repository (``hook_ids``), unless the brief carries ``Gate cleared: <hook id> <repo>#<n>`` for
    that hook with the pull request in ``merged_prs`` and merged after the block's own timestamp. Reads nothing."""
    if not rows:
        return None
    newest = max(rows, key=lambda r: r.at)
    if newest.outcome != BLOCKED_OUTCOME:
        return None
    hook = next((h for h in sorted(hook_ids) if _names_hook(newest.blocker, h)), None)
    if hook is None:
        return None
    merged = set(merged_prs)
    for match in _GATE_CLEARED.finditer(brief):
        pr = match[2]
        if match[1] == hook and pr in merged and merged_at.get(pr, "") > newest.at:
            return None
    return hook, newest.blocker


def merges_from_clone_log(
    repo: str, log: str, tickets: Iterable[str], *, evidence_prefix: str
) -> dict[str, tuple[str, ...]]:
    """The merges one canonical clone's ``git log --format=%H<TAB>%s`` names for each ticket asked about.

    A squash merge titled ``... (#123)`` reads ``repo#123``; one with no number reads ``repo@<short sha>``. A change-control
    evidence commit is not implementation and never counts."""
    wanted = set(tickets)
    found: dict[str, set[str]] = {}
    for line in log.splitlines():
        sha, _, subject = line.partition("\t")
        if not sha or subject.lower().startswith(evidence_prefix.lower()):
            continue
        number = _NUMBERED_SQUASH.search(subject)
        name = f"{repo}#{number[1]}" if number else f"{repo}@{sha[:9]}"
        for ticket in set(_TICKET.findall(subject)) & wanted:
            found.setdefault(ticket, set()).add(name)
    return {ticket: tuple(sorted(names)) for ticket, names in found.items()}


def closer_route(
    ticket: str,
    kind: str,
    *,
    merged_prs: Iterable[str] = (),
    built: Iterable[ModelLabFillBuiltReport] = (),
    exempt_kinds: Iterable[str] = CLOSER_EXEMPT_KINDS,
    closer: str = CLOSER_NODE,
) -> ModelLabFillCloserRoute | None:
    """The route to the closer for a ticket, or None when a lane may be dispatched for it.

    The newest passing already-built report of the ticket supplies the evidence; a report whose falsifiers did not pass
    stops nothing, because the closer closes on evidence and a failed falsifier says the work is not done."""
    if kind in set(exempt_kinds):
        return None
    prs = tuple(sorted(set(merged_prs)))
    passing = [r for r in built if r.ticket == ticket and r.falsifiers_passed]
    report = max(passing, key=lambda r: r.reported_at, default=None)
    if prs or kind == DOD_VERIFY_KIND:
        reason = EnumLabFillCloserReason.IMPLEMENTATION_MERGED
    elif report is not None:
        reason = EnumLabFillCloserReason.ALREADY_BUILT
    else:
        return None
    return ModelLabFillCloserRoute(
        ticket=ticket,
        reason=reason,
        prs=prs,
        lane=report.lane if report else "",
        evidence=report.evidence if report else "",
        closer=closer,
    )


def merged_by_ticket(
    sources: Iterable[Mapping[str, Iterable[str]]],
) -> dict[str, tuple[str, ...]]:
    """The union of several merged-work readings (the PR watcher, each canonical clone), ticket to sorted pull requests."""
    union: dict[str, set[str]] = {}
    for source in sources:
        for ticket, prs in source.items():
            union.setdefault(ticket, set()).update(prs)
    return {ticket: tuple(sorted(prs)) for ticket, prs in union.items()}
