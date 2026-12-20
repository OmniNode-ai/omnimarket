# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket closer's second candidate source: merged changes named by the PR watcher state (OMN-25856).

``WatcherMergedCandidateSource`` draws a candidate from the watcher's recorded merges: a change merged
inside the window, whose title names a ticket that is not Done or Canceled and which has no other open
pull request. It reads no contract file and no host-local report, so a ticket whose change merged is
examined whatever any lane wrote about itself. The candidates then take the existing path: the DoD verifier,
the flip predicate, the ticket write node. ``UnionCandidateSource`` joins it to the contract source.
A source that cannot read says why: the reading is unread, never an empty success.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import zip_longest
from pathlib import Path
from typing import Any

from omnimarket.handlers.rules_lab_fill_tickets import parse_criteria
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelProofCloseRequest,
)
from omnimarket.models.ticket_closer import ModelCloserCandidate
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    open_prs,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    read_watcher_state,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import criteria_revision
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.closer_protocols import (
    ProtocolCloserCandidateSource,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ProtocolCloserMergeReader,
    ProtocolCloserRuntimeReceipts,
    ProtocolCloserTicketReader,
)

_ID = re.compile(r"(?<![0-9])(OMN-[0-9]+)(?![0-9])")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_SKIPPED_STATES = frozenset({"done", "canceled", "cancelled"})


class WatcherMergedCandidateSource:
    """Candidates read from the watcher state's merges, tickets and open pull requests."""

    def __init__(
        self,
        *,
        state_path: Path,
        scope: ModelCloseoutScopeOverlay,
        clock: Callable[[], datetime],
        tickets: ProtocolCloserTicketReader,
        merges: ProtocolCloserMergeReader | None = None,
        receipts: ProtocolCloserRuntimeReceipts | None = None,
        lookback: timedelta = timedelta(days=3),
    ) -> None:
        self._state_path = state_path
        self._scope = scope
        self._clock = clock
        self._tickets = tickets
        self._merges = merges
        self._receipts = receipts
        self._lookback = lookback
        self.ticket_read_failed = 0
        self.unread_cause = ""
        self.unread_repositories: tuple[str, ...] = ()

    def _merged_in_window(self, state: dict[str, Any], now: datetime) -> dict[str, str]:
        """Ticket id -> the merge sha the record names ('' when none), newest merge first."""
        merges = state.get("merges")
        if not isinstance(merges, dict):
            return {}
        floor = now - self._lookback
        dated: list[tuple[datetime, str, str]] = []
        for record in merges.values():
            if not isinstance(record, dict):
                continue
            try:
                merged_at = datetime.strptime(
                    str(record.get("merged_at")), _STAMP
                ).replace(tzinfo=UTC)
            except ValueError:
                continue
            if merged_at < floor:
                continue
            sha = str(record.get("sha") or record.get("merge_commit") or "")
            for ticket_id in _ID.findall(str(record.get("title", ""))):
                dated.append((merged_at, ticket_id, sha))
        found: dict[str, str] = {}
        for _, ticket_id, sha in sorted(dated, reverse=True):
            found.setdefault(ticket_id, sha)
        return found

    def candidates(
        self, now: datetime, limit: int
    ) -> list[ModelCloserCandidate] | None:
        self.ticket_read_failed = 0
        self.unread_cause = ""
        self.unread_repositories = ()
        state, why = read_watcher_state(self._state_path, self._clock(), self._scope)
        if state is None:
            self.unread_cause = f"watcher_state:{why}"
            return None
        merged = self._merged_in_window(state, self._clock())
        held = open_prs(state, self._scope)
        located: dict[str, tuple[str, str]] = {}
        if self._merges is not None and merged:
            located = self._merges.merge_many(merged)
            self.unread_repositories = tuple(
                getattr(self._merges, "unread_repositories", ())
            )
        receipts = (self._receipts.read() if self._receipts is not None else None) or ()
        candidates: list[ModelCloserCandidate] = []
        reads = failed = 0
        first_cause = ""
        for ticket_id, record_sha in merged.items():
            if ticket_id in held:
                continue  # another open pull request names it: not all merged
            reads += 1
            reading = self._tickets.read(ticket_id)
            if reading is None:
                failed += 1
                self.ticket_read_failed = failed
                first_cause = first_cause or str(
                    getattr(self._tickets, "last_failure", None) or "no answer"
                )
                continue
            ticket_state, description = reading
            if ticket_state.lower() in _SKIPPED_STATES:
                continue
            criteria = parse_criteria(description)
            if not criteria:
                continue
            # A watcher record can nominate a ticket but cannot bind a Git clone.
            # Without a matching clone, withhold the revision from runtime proof.
            clone, sha = located.get(
                ticket_id, ("", record_sha if self._merges is None else "")
            )
            candidates.append(
                ModelCloserCandidate(
                    ticket_id=ticket_id,
                    criteria=criteria,
                    criteria_revision=criteria_revision(description),
                    all_prs_merged=True,
                    runtime_proof=ModelProofCloseRequest(
                        ticket_id=ticket_id,
                        change_merged=True,
                        change_sha=sha,
                        repo_path=clone,
                        receipts=receipts,
                    ),
                )
            )
            if len(candidates) >= limit:
                break
        if failed and (failed == reads or failed * 2 > reads):
            self.unread_cause = f"ticket_read:{first_cause}"
            return None
        return candidates


class UnionCandidateSource:
    """The candidates of two sources, interleaved, the first source's candidate kept on a ticket id collision.

    Unread only when both sources are unread; one that read carries the run.
    """

    def __init__(
        self,
        first: ProtocolCloserCandidateSource,
        second: ProtocolCloserCandidateSource,
    ) -> None:
        self._sources = (first, second)
        self.ticket_read_failed = 0
        self.unread_cause = ""
        self.unread_repositories: tuple[str, ...] = ()

    def candidates(
        self, now: datetime, limit: int
    ) -> list[ModelCloserCandidate] | None:
        answers = [source.candidates(now, limit) for source in self._sources]
        self.ticket_read_failed = sum(
            int(getattr(s, "ticket_read_failed", 0) or 0) for s in self._sources
        )
        self.unread_repositories = tuple(
            dict.fromkeys(
                r for s in self._sources for r in getattr(s, "unread_repositories", ())
            )
        )
        if all(answer is None for answer in answers):
            # The first source's cause leads (blank leaves the handler's own wording); the
            # second reads the same watcher state, so it adds no cause of its own.
            self.unread_cause = str(getattr(self._sources[0], "unread_cause", "") or "")
            return None
        self.unread_cause = ""
        seen: set[str] = set()
        merged: list[ModelCloserCandidate] = []
        # Interleaved, so neither source's batch starves the other when the limit is reached.
        for pair in zip_longest(*(answer or () for answer in answers)):
            for candidate in pair:
                if candidate is not None and candidate.ticket_id not in seen:
                    seen.add(candidate.ticket_id)
                    merged.append(candidate)
        return merged[:limit]

    @property
    def sources(self) -> tuple[ProtocolCloserCandidateSource, ...]:
        return self._sources


__all__ = (
    "UnionCandidateSource",
    "WatcherMergedCandidateSource",
)
