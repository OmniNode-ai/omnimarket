# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The GitHub gateway bound to the sprint and scheduled closers (OMN-25459).

``GatewayOpenPullRequests`` answers ``open_for`` from one ``open_pr_facts`` read of
``node_github_repo_gateway_effect`` per scope repository, so the closer needs no copy of the
PR watcher's state file on the host it runs on. Each answer is folded into the watcher-state
record shape and matched by ``closer_pr_rules.open_prs``, the same rule the closeout sweep
applies to the watcher state: a ticket id in a pull request's title or head branch, the
evidence repository and ``evidence(...)`` titles left out.

A read that cannot be taken as complete is ``None``, never an empty set: a gateway that does
not answer, an answer that is not the ``open_pr_facts`` result and an answer cut at the
request's limit each leave the open pull requests unread, and the candidate source reads its
candidates as unread instead of deciding every ticket's pull requests are merged.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.model_gateway_node_skew import GatewayReadError
from omnimarket.models.model_github_gateway_io import (
    MAX_LIST_LIMIT,
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelOpenPrFactsResult,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    open_prs,
)

_LOG = logging.getLogger(__name__)


class GatewayOpenPullRequests:
    """The real backend open-pull-request source: the GitHub gateway, read over the bus."""

    def __init__(
        self,
        gateway: Callable[[ModelGithubGatewayRequest], GithubGatewayResult],
        scope: ModelCloseoutScopeOverlay,
        read_timeout_s: float,
    ) -> None:
        self._gateway = gateway
        self._scope = scope
        self.read_timeout_s = read_timeout_s

    def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str] | None:
        try:
            return self._open_for(ticket_ids)
        except GatewayReadError as exc:
            _LOG.warning("%s", exc)
            return None

    def hold_before_done(
        self, ticket_id: str, remaining_s: Callable[[], float]
    ) -> str | None:
        """Recheck every repository after verification, preserving time for the writer."""
        try:
            opened = self._open_for(frozenset({ticket_id}), remaining_s)
        except GatewayReadError as exc:
            return str(exc)
        if ticket_id in opened:
            return "an open pull request still names this ticket"
        if remaining_s() < 0:
            return "dispatch budget exhausted before ticket write and readback"
        return None

    def _open_for(
        self,
        ticket_ids: frozenset[str],
        remaining_s: Callable[[], float] | None = None,
    ) -> frozenset[str]:
        records: dict[str, Any] = {}
        for repository in self._scope.pr_repositories:
            slug = f"{self._scope.github_owner}/{repository.name}"
            if remaining_s is not None and remaining_s() < self.read_timeout_s:
                raise GatewayReadError(
                    f"insufficient dispatch budget to recheck {slug}"
                )
            result = self._read(slug)
            for fact in result.prs:
                records[f"{repository.name}#{fact.number}"] = {
                    "facts": {
                        "state": "OPEN",
                        "repo": repository.name,
                        "number": fact.number,
                        "title": fact.title,
                        "head_ref": fact.head_ref,
                    }
                }
        opened = open_prs({"prs": records}, self._scope)
        return frozenset(ticket_id for ticket_id in ticket_ids if ticket_id in opened)

    def _read(self, slug: str) -> ModelOpenPrFactsResult:
        request = ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.OPEN_PR_FACTS,
            repo=slug,
            limit=MAX_LIST_LIMIT,
        )
        try:
            result = self._gateway(request)
        except (GatewayReadError, TimeoutError) as exc:
            _LOG.warning("open pull requests of %s unread: %s", slug, exc)
            raise GatewayReadError(f"open pull requests unread for {slug}") from exc
        if not isinstance(result, ModelOpenPrFactsResult):
            raise GatewayReadError(
                f"open pull requests unread for {slug}: wrong result type"
            )
        if result.repo != slug:
            raise GatewayReadError(
                f"open pull requests unread for {slug}: wrong repository"
            )
        if result.truncated:
            raise GatewayReadError(
                f"open pull requests unread for {slug}: truncated answer"
            )
        # An omitted list defaults to [] on the wire model. Only an explicit
        # empty list establishes that this repository had no open PRs.
        count = len(result.prs)
        if (
            "prs" not in result.model_fields_set
            or (result.total_count is not None and result.total_count != count)
            or len({pr.number for pr in result.prs}) != count
        ):
            raise GatewayReadError(
                f"open pull requests unread for {slug}: incomplete answer"
            )
        return result
