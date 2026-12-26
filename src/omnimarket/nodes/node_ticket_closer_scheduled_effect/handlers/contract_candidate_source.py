# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract-index candidate source of the ticket closer (OMN-24138).

``ContractCandidateSource`` reads the candidate tickets from the contracts on a product
default branch and the merges naming them: a ticket is a candidate when its contract
exists, its newest default-branch squash merge names it, none of its pull requests is
still open, and its own state is an eligible one with unchecked criteria. Each call
rotates a cursor through the contract ids, newest first, scanning at most ``scan_limit``
of them, so the same unflippable tickets are not re-read every run and a fresh process
reads the recent tickets before the long-closed ones. A part of the reading that
cannot be read is ``None``: the reading is unread, never an empty success.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Protocol

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.rules_lab_fill_tickets import parse_criteria
from omnimarket.models.closeout_scope_overlay import (
    ModelCloseoutScopeOverlay,
)
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelProofCloseRequest,
    ModelRuntimeReceipt,
)
from omnimarket.models.ticket_closer import ModelCloserCandidate
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_contract_index import (
    ProtocolContractIndex,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
)


class ProtocolCloserTicketReader(Protocol):
    """One ticket's own reading."""

    def read(self, ticket_id: str) -> tuple[str, str] | None:
        """The ticket's (state name, description); None when it cannot be read."""
        ...


class ProtocolCloserMergeReader(Protocol):
    """One ticket's merge on the product default branches."""

    def merge_many(self, ticket_ids: Collection[str]) -> dict[str, tuple[str, str]]:
        """The (clone path, merge commit sha) of the newest squash merge naming each
        ticket on a repository's default branch, read once for the whole set; an id with
        no merge is absent."""
        ...


class ProtocolCloserOpenPullRequests(Protocol):
    """The pull requests still open for a set of tickets."""

    def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str] | None:
        """The subset of the ids that still have an open pull request; None when that
        cannot be read."""
        ...


class ProtocolCloserRuntimeReceipts(Protocol):
    """The passing runtime receipts of the build the dev runtime runs (OMN-26906)."""

    def read(self) -> tuple[ModelRuntimeReceipt, ...] | None:
        """The lab-pass and deploy-agent receipts, read once for the run; None when they
        cannot be read."""
        ...


def _suffix(ticket_id: str) -> int:
    return int(ticket_id.rsplit("-", 1)[-1])


class GitCloneMergeReader:
    """The newest squash merge naming each ticket on each listed repository's ``origin``
    default branch.

    ``merge_many`` reads each clone once per run (OMN-26152): one ``git log`` of the
    subject and body of the commits since a bounded horizon, an id to merge map built in
    memory, every id answered from it. The answer is the one the per-ticket
    ``git log -1 --grep`` gave: the first commit in log order naming the id on a clone,
    and the newest committer time across clones. A repository that cannot be read — no
    clone, no ``origin`` branch, a failed log — is skipped, and so is every repository
    past ``max_git_processes`` for the run: the answer comes from the repositories that
    were read, an id no read repository names is absent, and ``unread_repositories``
    names the rest.
    """

    # An id as the per-ticket grep matched it: not glued to a digit on either side.
    _ID = re.compile(r"(?<![0-9])(OMN-[0-9]+)(?![0-9])")
    _RECORD = "\x1e"
    _FIELD = "\x1f"

    def __init__(
        self,
        home: Path,
        overlay: ModelCloseoutScopeOverlay,
        *,
        horizon_days: int | None = 400,
        max_git_processes: int = 16,
    ) -> None:
        if max_git_processes <= 0:
            raise ValueError("max_git_processes must be positive")
        self._home = home
        self._overlay = overlay
        self._horizon_days = horizon_days
        self._max_git_processes = max_git_processes
        # The repositories the last ``merge_many`` could not read, in scan order.
        self.unread_repositories: tuple[str, ...] = ()

    # One repository's log that takes longer is unread, not waited on.
    _GIT_TIMEOUT_SECONDS = 60.0

    @staticmethod
    def _git(clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(clone), *args],
            capture_output=True,
            text=True,
            check=False,
            env=scrub_git_location_env(os.environ),
            timeout=GitCloneMergeReader._GIT_TIMEOUT_SECONDS,
        )

    @classmethod
    def run_git(cls, clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        """One git read of a clone, in the bound and environment the merge reads use."""
        return cls._git(clone, *args)

    def _index(self, clone: Path, ref: str) -> dict[str, tuple[int, str]] | None:
        """The first commit naming each id on the clone's ref, in log order; None when
        the log cannot be read."""
        args = ["log", ref, f"--format=%H{self._FIELD}%ct{self._FIELD}%B{self._RECORD}"]
        if self._horizon_days is not None:
            args.append(f"--since={self._horizon_days}.days.ago")
        log = self._git(clone, *args)
        if log.returncode != 0:
            return None
        index: dict[str, tuple[int, str]] = {}
        for record in log.stdout.split(self._RECORD):
            sha, _, rest = record.strip("\n").partition(self._FIELD)
            stamp, _, message = rest.partition(self._FIELD)
            if not sha:
                continue
            when = int(stamp) if stamp.isdigit() else -1
            for ticket_id in self._ID.findall(message):
                index.setdefault(ticket_id, (when, sha.strip()))
        return index

    def _scan(
        self, wanted: frozenset[str]
    ) -> dict[str, dict[str, tuple[int, str, Path]]]:
        """Each id's newest merge on each repository read, by repository name.

        ``unread_repositories`` names every repository not read: one with no clone, one
        whose log failed and one past the process bound.
        """
        found: dict[str, dict[str, tuple[int, str, Path]]] = {}
        unread: list[str] = []
        spawned = 0
        for repository in self._overlay.pr_repositories:
            clone = clone_path(self._home, repository)
            index = None
            if clone.is_dir() and spawned < self._max_git_processes:
                spawned += 1
                try:
                    index = self._index(clone, f"origin/{repository.default_branch}")
                except subprocess.TimeoutExpired:
                    index = None
            if index is None:
                unread.append(repository.name)
                continue
            found[repository.name] = {
                ticket_id: (*index[ticket_id], clone)
                for ticket_id in wanted & index.keys()
            }
        self.unread_repositories = tuple(unread)
        return found

    def merge_many(self, ticket_ids: Collection[str]) -> dict[str, tuple[str, str]]:
        """The (clone path, merge sha) of each id's newest merge; ids with none absent."""
        newest: dict[str, tuple[int, str, Path]] = {}
        for merges in self._scan(frozenset(ticket_ids)).values():
            for ticket_id, (when, sha, clone) in merges.items():
                held = newest.get(ticket_id)
                if held is None or when > held[0]:
                    newest[ticket_id] = (when, sha, clone)
        return {t: (str(clone), sha) for t, (_, sha, clone) in newest.items()}

    def merges_by_repository(self, ticket_id: str) -> dict[str, tuple[str, str]]:
        """The (clone path, merge sha) of the id's newest merge in each repository,
        the newest of them first."""
        held = [
            (name, merges[ticket_id])
            for name, merges in self._scan(frozenset((ticket_id,))).items()
            if ticket_id in merges
        ]
        held.sort(key=lambda item: item[1][0], reverse=True)
        return {name: (str(clone), sha) for name, (_, sha, clone) in held}

    def merge(self, ticket_id: str) -> tuple[str, str] | None:
        return self.merge_many((ticket_id,)).get(ticket_id)


class ContractCandidateSource:
    """The real backend candidate source: contracts, merges, tickets and open pull requests.

    Each call rotates a cursor through the contract ids from the highest id down, scanning
    at most ``scan_limit`` of them, so the same unflippable tickets are not re-read every
    run. The cursor lives in the process and restarts with it, so the scan starts at the
    newest ids: a ticket merged today is reached in the first run, not after the thousands
    of long-Done contracts below it (OMN-26704). ``None`` is the
    reading that could not be taken — the contracts could not be listed, or the open
    pull requests could not be read — never an empty success.
    """

    def __init__(
        self,
        *,
        contracts: ProtocolContractIndex,
        merges: ProtocolCloserMergeReader,
        tickets: ProtocolCloserTicketReader,
        open_prs: ProtocolCloserOpenPullRequests,
        eligible_states: frozenset[str],
        scan_limit: int,
        receipts: ProtocolCloserRuntimeReceipts | None = None,
    ) -> None:
        if scan_limit <= 0:
            raise ValueError("scan_limit must be positive")
        self._contracts = contracts
        self._merges = merges
        self._tickets = tickets
        self._open_prs = open_prs
        self._eligible = frozenset(state.lower() for state in eligible_states)
        self._scan_limit = scan_limit
        self._receipts = receipts
        self._cursor: int | None = (
            None  # the integer suffix last scanned; None before the first run
        )
        # Reads of the last run that returned nothing, and why the run was unread
        # because of them ("" when it was not).
        self.ticket_read_failed = 0
        self.unread_cause = ""
        # The repositories whose merges the last run could not read; the run goes on
        # with the rest and names them.
        self.unread_repositories: tuple[str, ...] = ()

    def _window(self, ids: list[str]) -> list[str]:
        # ids are newest first; the next window is the ids below the cursor, wrapping
        # to the newest when none is left.
        start = next(
            (
                i
                for i, ticket_id in enumerate(ids)
                if self._cursor is None or _suffix(ticket_id) < self._cursor
            ),
            0,
        )
        window = ids[start : start + self._scan_limit]
        if window:
            self._cursor = _suffix(window[-1])
        return window

    def candidates(
        self, now: datetime, limit: int
    ) -> list[ModelCloserCandidate] | None:
        self.ticket_read_failed = 0
        self.unread_cause = ""
        self.unread_repositories = ()
        ids = sorted(self._contracts.contract_ids(), key=_suffix, reverse=True)
        if not ids:
            return None
        window = self._window(ids)
        found = self._merges.merge_many(window)
        self.unread_repositories = tuple(
            getattr(self._merges, "unread_repositories", ())
        )
        if self.unread_repositories and not found:
            # Nothing was found while a repository was unread: the run did not read
            # its merges, it did not find none.
            self.unread_cause = "merge_read:" + ",".join(self.unread_repositories)
            return None
        merges = {t: found[t] for t in window if t in found}
        open_ids = self._open_prs.open_for(frozenset(merges))
        if open_ids is None:
            return None
        # Receipts of the running build, read once per run. An unreadable reader gives no
        # receipts, so every merged ticket is held, never closed on a guess.
        receipts = (self._receipts.read() if self._receipts is not None else None) or ()
        candidates: list[ModelCloserCandidate] = []
        reads = 0
        failed = 0
        first_cause = ""
        for ticket_id, (clone, sha) in merges.items():
            if ticket_id in open_ids:
                continue  # an open pull request means not all merged
            reads += 1
            reading = self._tickets.read(ticket_id)
            if reading is None:
                failed += 1
                self.ticket_read_failed = failed
                first_cause = first_cause or str(
                    getattr(self._tickets, "last_failure", None) or "no answer"
                )
                continue
            state, description = reading
            if state.lower() not in self._eligible:
                continue
            criteria = parse_criteria(description)
            if not criteria:
                continue
            candidates.append(
                ModelCloserCandidate(
                    ticket_id=ticket_id,
                    criteria=criteria,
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
        # All or over half of the reads failed: the run did not read its tickets, it
        # did not find none to close.
        if failed and (failed == reads or failed * 2 > reads):
            self.unread_cause = f"ticket_read:{first_cause}"
            return None
        return candidates
