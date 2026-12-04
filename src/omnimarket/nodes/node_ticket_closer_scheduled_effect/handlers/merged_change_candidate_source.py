# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-change candidate source of the ticket closer (OMN-26878).

``MergedChangeCandidateSource`` takes its candidates from the PR watcher's recorded
``merges`` (the state file's ``merges`` map), not from text a lane wrote about itself: a
ticket whose change merged after its lane ended is offered. Every merge since ``since``
whose title names an OMN id is deduped by ticket (newest merge wins), the ticket is read,
a ticket with an open pull request or in an ineligible state or with no criteria is
dropped. A state that cannot be read as current is ``None``, never an empty success.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from omnimarket.handlers.rules_lab_fill_tickets import parse_criteria
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelProofCloseRequest,
)
from omnimarket.models.ticket_closer import ModelCloserCandidate
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
    read_watcher_state,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ProtocolCloserOpenPullRequests,
    ProtocolCloserTicketReader,
)

_ID = re.compile(r"(?<![0-9])(OMN-[0-9]+)(?![0-9])")


def _merged_at(record: object) -> datetime | None:
    stamp = record.get("merged_at") if isinstance(record, dict) else None
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


def merged_tickets(
    merges: dict[str, object], since: datetime
) -> dict[str, tuple[str, str]]:
    """Ticket id -> (repository name, merge sha) of its newest merge since ``since``."""
    newest: dict[str, tuple[datetime, str, str]] = {}
    for record in merges.values():
        when = _merged_at(record)
        if when is None or when < since or not isinstance(record, dict):
            continue
        repo, sha, title = (
            record.get("repo"),
            record.get("merge_sha"),
            record.get("title"),
        )
        if not (
            isinstance(repo, str) and isinstance(sha, str) and isinstance(title, str)
        ):
            continue
        for ticket_id in _ID.findall(title):
            held = newest.get(ticket_id)
            if held is None or when > held[0]:
                newest[ticket_id] = (when, repo, sha)
    return {t: (repo, sha) for t, (_, repo, sha) in newest.items()}


class MergedChangeCandidateSource:
    """Candidates from the watcher's merges since ``since``, deduped by ticket."""

    def __init__(
        self,
        *,
        state_path: Path,
        home: Path,
        scope: ModelCloseoutScopeOverlay,
        clock: Callable[[], datetime],
        since: datetime,
        tickets: ProtocolCloserTicketReader,
        open_prs: ProtocolCloserOpenPullRequests,
        eligible_states: frozenset[str],
    ) -> None:
        self._state_path = state_path
        self._home = home
        self._scope = scope
        self._clock = clock
        self._since = since
        self._tickets = tickets
        self._open_prs = open_prs
        self._eligible = frozenset(s.lower() for s in eligible_states)
        self.ticket_read_failed = 0
        self.unread_cause = ""

    def candidates(
        self, now: datetime, limit: int
    ) -> list[ModelCloserCandidate] | None:
        self.ticket_read_failed = 0
        self.unread_cause = ""
        state, why = read_watcher_state(self._state_path, self._clock(), self._scope)
        merges = state.get("merges") if state else None
        if not isinstance(merges, dict):
            self.unread_cause = why or "watcher state carries no merges"
            return None
        found = merged_tickets(merges, self._since)
        open_ids = self._open_prs.open_for(frozenset(found))
        if open_ids is None:
            return None
        by_name = {r.name: r for r in self._scope.pr_repositories}
        out: list[ModelCloserCandidate] = []
        failed = reads = 0
        for ticket_id in sorted(
            found, key=lambda t: int(t.rsplit("-", 1)[-1]), reverse=True
        ):
            repo, sha = found[ticket_id]
            if ticket_id in open_ids or repo not in by_name:
                continue
            reads += 1
            reading = self._tickets.read(ticket_id)
            if reading is None:
                failed += 1
                self.ticket_read_failed = failed
                continue
            ticket_state, description = reading
            if ticket_state.lower() not in self._eligible:
                continue
            criteria = parse_criteria(description)
            if not criteria:
                continue
            out.append(
                ModelCloserCandidate(
                    ticket_id=ticket_id,
                    criteria=criteria,
                    all_prs_merged=True,
                    runtime_proof=ModelProofCloseRequest(
                        ticket_id=ticket_id,
                        change_merged=True,
                        change_sha=sha,
                        repo_path=str(clone_path(self._home, by_name[repo])),
                    ),
                )
            )
            if len(out) >= limit:
                break
        if failed and failed * 2 >= reads:
            self.unread_cause = "ticket_read"
            return None
        return out
