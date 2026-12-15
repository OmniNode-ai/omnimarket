# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Six-field open-PR listing and bounded GraphQL error text.

Kept apart from :mod:`omnimarket.github_api` so that file does not grow.
"""

from __future__ import annotations

import re
import urllib.error
from typing import Any, Protocol

_ERROR_TEXT_LIMIT = 300
_HTML_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

OPEN_PR_SUMMARY_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN], first: 50, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        title
        isDraft
        mergeStateStatus
        reviewDecision
        headRefName
      }
    }
  }
}
"""


def bounded_error_text(raw: str) -> str:
    """Cut an error body to something a log line can carry.

    A non-JSON body (GitHub's HTML 5xx page) is reduced to its ``<title>``;
    anything else is truncated.
    """
    text = raw.strip()
    if text[:1] in ("{", "["):
        return text[:_ERROR_TEXT_LIMIT]
    match = _HTML_TITLE.search(text)
    if match:
        return " ".join(match.group(1).split())[:_ERROR_TEXT_LIMIT]
    return text[:_ERROR_TEXT_LIMIT]


def http_error_message(exc: urllib.error.HTTPError) -> str:
    """Message for a GraphQL HTTP error: status plus bounded body text."""
    detail = bounded_error_text(exc.read().decode("utf-8", errors="replace"))
    return f"HTTP {exc.code}: {detail}" if detail else str(exc)


class _GraphqlClient(Protocol):
    def _graphql(self, query: str, variables: dict[str, object]) -> dict[str, Any]: ...


class OpenPrSummaryMixin:
    """Adds ``fetch_open_pr_summaries`` to a transport that has ``_graphql``."""

    def fetch_open_pr_summaries(
        self: _GraphqlClient, repo: str
    ) -> list[dict[str, Any]]:
        """Fetch the six fields of every open PR, 50 per page, no nested data."""
        owner, sep, name = repo.partition("/")
        if not owner or not sep or not name:
            raise ValueError(f"invalid repo slug: {repo!r}")
        summaries: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            variables: dict[str, object] = {"owner": owner, "name": name}
            if cursor:
                variables["after"] = cursor
            data = self._graphql(OPEN_PR_SUMMARY_QUERY, variables)
            pr_conn = (data.get("repository") or {}).get("pullRequests") or {}
            summaries.extend(n for n in pr_conn.get("nodes") or [] if n)
            page_info = pr_conn.get("pageInfo") or {}
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")
        return summaries
