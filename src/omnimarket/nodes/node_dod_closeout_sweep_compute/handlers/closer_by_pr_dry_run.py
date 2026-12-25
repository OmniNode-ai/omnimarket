# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only dry run of the closer's by-PR decision over the last N days of merges (OMN-25856)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
    DECISION_CLOSE,
    TicketFacts,
    decide,
    open_prs,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    merged_from_subjects,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
)


def recent_subjects(
    home: Path, overlay: ModelCloseoutScopeOverlay, days: int
) -> tuple[dict[str, list[str]], list[str]]:
    """Merge subjects of the last ``days`` days on each clone's own default branch."""
    found: dict[str, list[str]] = {}
    unread: list[str] = []
    for repository in overlay.pr_repositories:
        clone = clone_path(home, repository)
        log = None
        if clone.is_dir():
            log = subprocess.run(
                [
                    "git",
                    "-C",
                    str(clone),
                    "log",
                    f"origin/{repository.default_branch}",
                    f"--since={days} days ago",
                    "--format=%s",
                ],
                capture_output=True,
                text=True,
                check=False,
                env=scrub_git_location_env(os.environ),
            )
        if log is None or log.returncode != 0:
            unread.append(repository.name)
        else:
            found[repository.name] = log.stdout.splitlines()
    return found, unread


def facts_from_rows(rows: dict[str, dict[str, Any]]) -> Callable[[str], TicketFacts]:
    """Ticket facts from a file the caller read from Linear: {id: {state, child_count, issue_class}}.
    A ticket the file omits reads as unreadable and is refused, never taken as a leaf."""

    def facts_of(ticket: str) -> TicketFacts:
        row = rows.get(ticket)
        if row is None:
            raise ValueError(f"{ticket}: no facts in the facts file")
        return TicketFacts(
            state=str(row.get("state", "")),
            child_count=int(row.get("child_count", 0)),
            issue_class=str(row.get("issue_class", "")),
        )

    return facts_of


def dry_run(
    subjects: dict[str, list[str]],
    watcher_state: dict[str, Any],
    overlay: ModelCloseoutScopeOverlay,
    facts_of: Callable[[str], TicketFacts],
) -> dict[str, Any]:
    merged: dict[str, list[str]] = {}
    for repo, rows in subjects.items():
        for ticket, prs in merged_from_subjects(repo, rows, overlay).items():
            merged.setdefault(ticket, []).extend(prs)
    opened = open_prs(watcher_state, overlay)
    close: list[dict[str, Any]] = []
    kept: dict[str, list[str]] = {}
    for ticket in sorted(merged, key=lambda t: int(t.split("-")[1])):
        verdict = decide(ticket, merged, opened, facts_of(ticket))
        if verdict.decision == DECISION_CLOSE:
            close.append({"ticket": ticket, "merged": list(verdict.merged)})
        else:
            kept.setdefault(verdict.exception, []).append(ticket)
    return {"would_close": close, "kept_open": kept}
