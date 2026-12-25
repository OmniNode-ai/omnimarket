# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fill each candidate's ``guard_facts`` from what this run read (OMN-28270).

The rules are ``node_dod_closeout_sweep_compute``'s; this module only reads the facts they take. The ticket's own
facts come from the read the candidate source already made, the pull request states from the watcher state and the
default-branch merge subjects, and the exclusion list from the settings store. A fact that is not read stays None,
so the rules hold on it by name. No source here reads the verdict a reopened Done rested on, so that stays None and
a reopened ticket holds unless proof landed after the reopening.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Protocol

from omnimarket.handlers.closer_exclusions import read_exclusions
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.closer_guard_facts import ModelCloserGuardFacts
from omnimarket.models.model_ticket_io import ModelCreateTicketResult
from omnimarket.models.ticket_closer import ModelCloserCandidate
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_carried_rules import (
    guard_facts_from_read,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    pr_states,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    GitCloneMergeSubjects,
    read_watcher_state,
)


class ProtocolCloserTicketAnswers(Protocol):
    def read_result(self, ticket_id: str) -> ModelCreateTicketResult | None: ...


class CloserGuardFactsReader:
    """The candidates of one run, each with the facts read about it."""

    def __init__(
        self,
        *,
        tickets: ProtocolCloserTicketAnswers,
        home: Path,
        scope: ModelCloseoutScopeOverlay,
        state_path: Path,
        clock: Callable[[], datetime],
        environ: Mapping[str, str],
    ) -> None:
        self._tickets = tickets
        self._home = home
        self._scope = scope
        self._state_path = state_path
        self._clock = clock
        self._environ = environ

    def fill(
        self, candidates: list[ModelCloserCandidate]
    ) -> list[ModelCloserCandidate]:
        if not candidates:
            return candidates
        now = self._clock()
        excluded = read_exclusions(None, now=now, environ=self._environ)
        watcher, _ = read_watcher_state(self._state_path, now, self._scope)
        subjects = GitCloneMergeSubjects(self._home, self._scope).subjects()
        pull_requests = pr_states(watcher, subjects)
        filled: list[ModelCloserCandidate] = []
        for candidate in candidates:
            read = self._tickets.read_result(candidate.ticket_id)
            facts = (
                ModelCloserGuardFacts(
                    excluded_ticket_ids=excluded, pull_requests=pull_requests
                )
                if read is None
                else guard_facts_from_read(
                    read,
                    excluded_ticket_ids=excluded,
                    pull_requests=pull_requests,
                )
            )
            filled.append(candidate.model_copy(update={"guard_facts": facts}))
        return filled
