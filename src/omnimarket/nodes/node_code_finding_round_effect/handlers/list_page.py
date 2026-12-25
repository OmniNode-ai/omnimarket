# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list as a page: one entry per finding, worst first (OMN-28236)."""

from __future__ import annotations

from collections.abc import Sequence

from omnimarket.nodes.node_code_finding_round_effect.handlers.judging import (
    SEVERITIES,
)
from omnimarket.nodes.node_code_finding_round_effect.models.model_code_finding_round import (
    ModelCodeFinding,
    ModelRoundState,
)

_HEADINGS = {
    "loses_data_or_answers": "Loses data or answers",
    "will_break": "Will break",
    "untidy": "Untidy",
}


def render_page(states: Sequence[ModelRoundState]) -> str:
    """One page from one or more agents' lists; a key is listed once."""
    entries: dict[str, ModelCodeFinding] = {}
    for state in states:
        for key, finding in state.findings.items():
            entries.setdefault(key, finding)
    opened = [f for f in entries.values() if f.status == "open"]
    closed = sum(f.status == "closed" for f in entries.values())
    listed = [f for f in opened if f.basis != "models"]
    leads = [f for f in opened if f.basis == "models"]
    lines = [
        "# Code findings",
        "",
        f"{len(listed)} on the list, {len(leads)} leads, {closed} closed, "
        f"{sum(s.refused_total for s in states)} refused by a check or a hand reading.",
    ]
    for title, note, entries_of in (
        ("List", "Proven by a deterministic reading or a hand check.", listed),
        ("Leads", "Two model readings only: not proven, not part of the list.", leads),
    ):
        lines += ["", f"# {title} ({len(entries_of)})", note]
        for severity in SEVERITIES:
            group = sorted(
                (f for f in entries_of if f.severity == severity),
                key=lambda f: (f.path, f.line),
            )
            if not group:
                continue
            lines += ["", f"## {_HEADINGS[severity]} ({len(group)})"]
            for f in group:
                lines += _entry(f)
    return "\n".join(lines) + "\n"


_BASIS = {
    "hand": "checked by hand",
    "reading": "a deterministic reading",
    "models": "two model readings",
}


def _entry(f: ModelCodeFinding) -> list[str]:
    tickets = ", ".join(f.covered_by_tickets) or "none found in the code copy"
    branches = ", ".join(f.covered_by_branches) or "none found"
    return [
        "",
        f"### `{f.path}:{f.line}` at {f.commit[:10]}",
        f"{f.sentence}",
        f"- Proof: {_BASIS[f.basis]}.",
        *([f"- Breaks: {f.breaks}"] if f.breaks else []),
        *[f"- `{e.path}:{e.line}` `{e.quote}`" for e in f.evidence],
        f"- Second reader: {f.second_reader}",
        f"- Tickets naming it: {tickets}. Recent branches touching it: {branches}. "
        f"Tracker searched: {'yes' if f.tracker_searched else 'no'}.",
        f"- Found by {f.agent}, check {f.check_id}, key {f.key}.",
    ]
