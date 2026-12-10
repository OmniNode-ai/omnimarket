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
    canonical_clone,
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
from omnimarket.nodes.node_dod_verify.services.repo_contract_from_gateway import (
    repo_contract_from_gateway,
)
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_gateway_io import (
    ModelRepoFileResult,
)

logger = logging.getLogger(__name__)


def ticket_token_pattern(ticket_id: str) -> re.Pattern[str]:
    """The exact, case-insensitive ticket-id token (see below)."""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(ticket_id)}(?!\d)", re.IGNORECASE)


class TicketLookup:
    """Mixin: the ticket-keyed lookups; the handler supplies ``_local`` and ``_merged_pr_facts``."""

    _local: DodEvidenceLocalSource

    _merged_pr_facts: Callable[[str, int], ModelTicketMergedPr | str | None]

    gateway_repo_file: Callable[..., ModelRepoFileResult | str]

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
        # The repositories come from the registry list (the watcher's ``repos``
        # table), joined with whatever clones this process holds: a repository
        # whose clone the runtime image lacks is still searched, through the
        # watcher's merge records and the GitHub read path.
        registry = self._local.registry_repositories()
        clones = self._local.product_repositories()
        if registry is None and clones is None:
            logger.warning("merged PRs of %s unresolved: no $OMNI_HOME", ticket_id)
            return ModelDodEvidenceGithubLookupResultEvent(
                correlation_id=command.correlation_id,
                operation=command.operation,
                resolved=False,
                detail="no canonical clone root ($OMNI_HOME) to search",
            )
        repos = sorted({*(registry or []), *(clones or [])})
        pattern = ticket_token_pattern(ticket_id)
        merged: list[ModelTicketMergedPr] = []
        unsearched: list[str] = []
        for repo in repos:
            candidates = self._local.merged_pr_candidates(repo, ticket_id, pattern)
            if not candidates and canonical_clone(repo) is None:
                # No clone and no watcher record: nothing says the ticket did not
                # merge here, so this is not an absence.
                unsearched.append(repo)
            for candidate in candidates:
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
        if not merged and unsearched:
            detail = (
                f"no merged pull request for {ticket_id} is recorded by the PR "
                "watcher, and no clone is readable for registry repositor"
                f"{'y' if len(unsearched) == 1 else 'ies'} "
                f"{', '.join(unsearched)}; install a read-only clone under "
                "$OMNI_HOME for each (or extend the watcher's merge window) so "
                "the search can answer."
            )
            logger.warning("merged PRs of %s unresolved: %s", ticket_id, detail)
            return ModelDodEvidenceGithubLookupResultEvent(
                correlation_id=command.correlation_id,
                operation=command.operation,
                resolved=False,
                detail=detail,
            )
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
            # No readable clone: read the file on the default branch through the
            # GitHub read path, which needs none.
            branch = self._local.default_branch_name(repo)
            if branch:
                path = f"contracts/{ticket_id}.yaml"
                read = repo_contract_from_gateway(
                    self.gateway_repo_file(repo, "", path, branch=branch)
                )
                sha = branch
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
