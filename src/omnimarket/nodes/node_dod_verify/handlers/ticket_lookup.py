# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Ticket-keyed merged-PR lookups of the dod_verify GitHub effect (OMN-25366).

Carved out of ``HandlerDodEvidenceGithubEffect`` so the baselined handler file
does not grow: the two lookups that resolve a ticket's contract from the
repository of its merged pull request, and the ticket-id token pattern.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from omnimarket.nodes.node_dod_verify.handlers.dod_evidence_local_source import (
    DodEvidenceLocalSource,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_evidence_github_lookup import (
    EnumDodEvidenceGithubOperation,
    ModelDodEvidenceGithubLookupCommand,
    ModelDodEvidenceGithubLookupResultEvent,
)
from omnimarket.nodes.node_dod_verify.models.model_durable_evidence_gate import (
    EnumRepoContractReadStatus,
    ModelRepoContractRead,
    ModelTicketMergedPr,
)

logger = logging.getLogger(__name__)


def ticket_token_pattern(ticket_id: str) -> re.Pattern[str]:
    """The exact, case-insensitive ticket-id token (see below)."""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(ticket_id)}(?!\d)", re.IGNORECASE)


class TicketLookup:
    """Mixin: the ticket-keyed lookups; the handler supplies ``_local`` and ``_merged_pr_facts``."""

    _local: DodEvidenceLocalSource

    _merged_pr_facts: Callable[[str, int], ModelTicketMergedPr | str | None]

    def _dispatch_ticket_lookup(
        self, command: ModelDodEvidenceGithubLookupCommand
    ) -> ModelDodEvidenceGithubLookupResultEvent:
        if command.operation == EnumDodEvidenceGithubOperation.LIST_TICKET_MERGED_PRS:
            return self._list_ticket_merged_prs(command)
        if (
            command.operation
            == EnumDodEvidenceGithubOperation.READ_REPO_DEFAULT_BRANCH_CONTRACT
        ):
            return self._read_repo_default_branch_contract(command)
        raise ValueError(f"Unknown operation: {command.operation!r}")

    def _list_ticket_merged_prs(
        self, command: ModelDodEvidenceGithubLookupCommand
    ) -> ModelDodEvidenceGithubLookupResultEvent:
        """OMN-25366: every merged PR naming the ticket in any product clone.

        Unlike ``_list_contract_repo_merged_prs`` this does not start from the
        repositories whose default branch carries the contract: a ticket's work
        can merge into a repository that holds no contract for it, and the caller
        must tell that from a ticket with no merged PR at all. Local reads only
        (the watcher's records and the clones' squash commits); a PR whose head,
        merge commit or merge time is unreadable leaves the list unresolved.
        """
        ticket_id = command.ticket_id or ""
        repos = self._local.product_repositories()
        if repos is None:
            logger.warning("merged PRs of %s unresolved: no $OMNI_HOME", ticket_id)
            return ModelDodEvidenceGithubLookupResultEvent(
                correlation_id=command.correlation_id,
                operation=command.operation,
                resolved=False,
                detail="no canonical clone root ($OMNI_HOME) to search",
            )
        pattern = ticket_token_pattern(ticket_id)
        merged: list[ModelTicketMergedPr] = []
        for repo in repos:
            for candidate in self._local.merged_pr_candidates(repo, ticket_id, pattern):
                number = candidate.get("number")
                if not isinstance(number, int) or number <= 0:
                    continue
                pr = self._merged_pr_facts(repo, number)
                if isinstance(pr, str):
                    logger.warning("merged PRs of %s unresolved: %s", ticket_id, pr)
                    return ModelDodEvidenceGithubLookupResultEvent(
                        correlation_id=command.correlation_id,
                        operation=command.operation,
                        resolved=False,
                        detail=pr,
                    )
                if pr is not None:
                    merged.append(pr)
        return ModelDodEvidenceGithubLookupResultEvent(
            correlation_id=command.correlation_id,
            operation=command.operation,
            merged_prs=tuple(merged),
        )

    def _read_repo_default_branch_contract(
        self, command: ModelDodEvidenceGithubLookupCommand
    ) -> ModelDodEvidenceGithubLookupResultEvent:
        """OMN-25366: the contract at the head of the repository's default branch."""
        repo = command.repo or ""
        ticket_id = command.ticket_id or ""
        sha, read = self._local.default_branch_contract(repo, ticket_id)
        if read is None:
            read = ModelRepoContractRead(
                status=EnumRepoContractReadStatus.ERROR,
                error=f"{repo}: default branch head or its contract is not readable",
            )
            sha = ""
        return ModelDodEvidenceGithubLookupResultEvent(
            correlation_id=command.correlation_id,
            operation=command.operation,
            repo_contract=read,
            read_commit_sha=sha,
        )
