# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which open changes the landing pass's heal step may push to (OMN-27684).

A target is one of our own changes, open for review, out of the merge queue, read conflicting, whose checks were read at
its head with none red. A change a lane has an open claim on (by its number, or by its title's ticket) or a ledger HOLD
names is a target that is held: it gets a ``held`` row and no push. Whether the conflicts are only ticket contracts is
the heal's own reading, made from git before any push.
"""

from __future__ import annotations

import re
from collections import Counter

from omnimarket.handlers.ledger_row_grammar import (
    Row,
    hold_release_state,
    parse_row,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal_targets import (
    ModelHealChange,
    ModelPrLandingHealTargets,
    ModelPrLandingHealTargetsRequest,
)

_TICKET = re.compile(r"\bOMN-\d+\b")


class HandlerPrLandingHealTargets:
    """COMPUTE: pick the heal targets from the watcher's changes and the ledger's claims and holds."""

    def handle(
        self, request: ModelPrLandingHealTargetsRequest
    ) -> ModelPrLandingHealTargets:
        claimed_prs, claimed_tickets = _open_claims(request.claim_rows)
        held_prs, held_repos = _holds(request.hold_rows)
        targets: dict[str, str] = {}
        head_refs: dict[str, str] = {}
        bases: dict[str, str] = {}
        holds: dict[str, str] = {}
        skipped: Counter[str] = Counter()
        for change in request.changes:
            why = _not_a_target(change, request)
            if why:
                skipped[why] += 1
                continue
            subject = change.subject
            targets[subject] = change.head_sha
            head_refs[subject] = change.head_ref
            bases[subject] = change.base
            ticket = _TICKET.search(change.title)
            if subject.lower() in held_prs or _repo(subject) in held_repos:
                holds[subject] = "a ledger HOLD names it"
            elif subject.lower() in claimed_prs:
                holds[subject] = "a lane has an open claim on it"
            elif ticket and ticket[0] in claimed_tickets:
                holds[subject] = "a lane has an open claim on its ticket"
        return ModelPrLandingHealTargets(
            targets=targets,
            head_refs=head_refs,
            bases=bases,
            holds=holds,
            skipped=dict(skipped),
        )


def _not_a_target(
    change: ModelHealChange, request: ModelPrLandingHealTargetsRequest
) -> str:
    if change.merge_state != "DIRTY":
        return "not conflicting"
    if _repo(change.subject) not in {r.lower() for r in request.repositories}:
        return "repository out of scope"
    if change.author not in request.authors:
        return "another author"
    if change.draft:
        return "draft"
    if change.queued:
        return "in a merge queue"
    if change.red_checks:
        return "red"
    if change.checks_sha != change.head_sha or not change.total_checks:
        return "checks not read at this head"
    if not change.head_ref or not change.base:
        return "no branch read"
    return ""


def _repo(subject: str) -> str:
    return subject.partition("#")[0].lower()


def _pr_key(value: str) -> str:
    """``owner/repo#n`` or ``repo#n``, as ``repo#n`` in lower case."""
    return value.strip().rpartition("/")[2].lower()


def _parsed(lines: tuple[str, ...], types: frozenset[str]) -> list[Row]:
    return [row for line in lines if (row := parse_row(line, types=types))]


def _open_claims(lines: tuple[str, ...]) -> tuple[set[str], set[str]]:
    """The pull requests and tickets of every lane whose newest CLAIM has no later TERMINAL."""
    rows = sorted(
        _parsed(lines, frozenset({"CLAIM", "TERMINAL"})), key=lambda r: r.stamp
    )
    live: dict[str, list[Row]] = {}
    for row in rows:
        lane = row.value("lane") or ""
        if row.row_type == "TERMINAL":
            live.pop(lane, None)
        else:
            live.setdefault(lane, []).append(row)
    claims = [row for found in live.values() for row in found]
    prs = {
        _pr_key(pr)
        for row in claims
        for pr in (row.value("pr") or "").split(",")
        if pr.strip()
    }
    return prs, {ticket for row in claims if (ticket := row.value("ticket"))}


def _holds(lines: tuple[str, ...]) -> tuple[set[str], set[str]]:
    """The pull requests named by a HOLD still in force, and the repositories held whole (no pr= and no surface=)."""
    rows = _parsed(lines, frozenset({"HOLD", "RELEASE"}))
    releases = [r for r in rows if r.row_type == "RELEASE"]
    prs: set[str] = set()
    repos: set[str] = set()
    for row in rows:
        if row.row_type != "HOLD":
            continue
        released, freed = hold_release_state(row, releases)
        if released:
            continue
        named = row.value("pr")
        if named:
            freed_keys = {_pr_key(f) for f in freed}
            prs |= {_pr_key(p) for p in named.split(",") if p.strip()} - freed_keys
        elif (repo := row.value("repo")) and not row.value("surface"):
            repos.add(_pr_key(repo))
    return prs, repos
