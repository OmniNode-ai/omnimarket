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
    lines = [
        "# Code findings",
        "",
        f"{len(opened)} open, {closed} closed, "
        f"{sum(s.refused_total for s in states)} refused by a check or a hand reading.",
        "Each entry is two model readings of the cited lines, not a proven defect.",
    ]
    for severity in SEVERITIES:
        group = sorted(
            (f for f in opened if f.severity == severity),
            key=lambda f: (f.path, f.line),
        )
        if not group:
            continue
        lines += ["", f"## {_HEADINGS[severity]} ({len(group)})"]
        for f in group:
            tickets = ", ".join(f.covered_by_tickets) or "none found in the code copy"
            branches = ", ".join(f.covered_by_branches) or "none found"
            lines += [
                "",
                f"### `{f.path}:{f.line}` at {f.commit[:10]}",
                f"{f.sentence}",
                f"- Breaks: {f.breaks}",
                *[f"- `{e.path}:{e.line}` `{e.quote}`" for e in f.evidence],
                f"- Second reader: {f.second_reader}",
                f"- Tickets naming it: {tickets}. Recent branches touching it: {branches}. "
                f"Tracker searched: {'yes' if f.tracker_searched else 'no'}.",
                f"- Found by {f.agent}, check {f.check_id}, key {f.key}.",
            ]
    return "\n".join(lines) + "\n"
