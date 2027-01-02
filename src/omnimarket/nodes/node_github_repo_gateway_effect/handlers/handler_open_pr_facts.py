# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway's open_pr_facts read: every open pull request with the facts the duplicate-fix guard folds over (OMN-22654).

It is its own handler file so that the dispatcher reaches it without importing the
gateway handler, which imports the dispatcher.
"""

from __future__ import annotations

from typing import Literal

from omnimarket.github_landing.github_landing_requests import (
    LIST_PAGE_SIZE,
    pull_requests_request,
)
from omnimarket.models.model_github_gateway_io import (
    MAX_LIST_LIMIT,
    ModelGithubGatewayRequest,
    ModelOpenPrFactsResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.read_operations import (
    _MAX_PAGES,
    _collect,
    _open_pr_fact,
)
from omnimarket.nodes.node_github_repo_gateway_effect.transport import (
    GitHubReadTransportProtocol,
)


def read_open_pr_facts(
    transport: GitHubReadTransportProtocol, request: ModelGithubGatewayRequest
) -> ModelOpenPrFactsResult:
    """Every open PR with the facts the duplicate-fix guard folds over (OMN-22654).

    One REST list of the open PRs, newest first, cut at the request's limit and flagged when cut.
    A request for ``MAX_LIST_LIMIT``, the most a list read can name, asks for every open PR and is
    cut only by the paging guard: its callers refuse a cut list, so a repository with more open PRs
    than that maximum would otherwise read as unknown to all of them (OMN-19355).
    The PR body does not travel: only its ``Fix-Check:`` and ``Fix-Cause:`` lines do.
    """
    limit = (
        _MAX_PAGES * LIST_PAGE_SIZE
        if request.limit >= MAX_LIST_LIMIT
        else request.limit
    )
    raw, total, cut = _collect(
        transport,
        pull_requests_request(
            request.repo, state="open", per_page=min(limit, LIST_PAGE_SIZE)
        ),
        item_key="value",
        limit=limit,
    )
    return ModelOpenPrFactsResult(
        repo=request.repo,
        prs=[_open_pr_fact(item) for item in raw],
        total_count=total,
        truncated=cut,
    )


class HandlerOpenPrFacts:
    """EFFECT: list a repository's open pull requests with their heads and fix markers."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def handle(
        self,
        request: ModelGithubGatewayRequest,
        transport: GitHubReadTransportProtocol,
    ) -> ModelOpenPrFactsResult:
        """Answer one open_pr_facts request over the given transport."""
        return read_open_pr_facts(transport, request)


__all__: list[str] = [
    "HandlerOpenPrFacts",
    "read_open_pr_facts",
]
