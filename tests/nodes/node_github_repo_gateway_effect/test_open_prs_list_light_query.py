# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""read_open_prs_list calls fetch_open_pr_summaries, not fetch_open_prs."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from typing import Any

import pytest

from omnimarket.github_api import GitHubApiError, GitHubHttpTransport, graphql
from omnimarket.nodes.node_github_repo_gateway_effect.read_operations import (
    read_open_prs_list,
)

_REPO = "OmniNode-ai/omnimarket"
_HEAD_REF = "omn-27177-head-ref"


class _Transport:
    def fetch_open_pr_summaries(self, repo: str) -> list[dict[str, Any]]:
        return [
            {
                "number": 77,
                "title": "t",
                "isDraft": False,
                "mergeStateStatus": "CLEAN",
                "reviewDecision": None,
                "headRefName": _HEAD_REF,
            }
        ]

    def fetch_open_prs(self, repo: str) -> list[dict[str, Any]]:
        raise AssertionError(
            "read_open_prs_list must call fetch_open_pr_summaries, not fetch_open_prs"
        )


def test_read_open_prs_list_calls_fetch_open_pr_summaries() -> None:
    result = read_open_prs_list(_Transport(), _REPO)
    assert result.prs[0].head_ref == _HEAD_REF
    assert result.count == 1


def test_fetch_open_pr_summaries_query_is_light(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = GitHubHttpTransport(token="t")
    recorded_queries: list[str] = []

    def _fake_graphql(query: str, variables: dict[str, object]) -> dict[str, Any]:
        recorded_queries.append(query)
        return {
            "repository": {
                "pullRequests": {
                    "nodes": [
                        {
                            "number": 77,
                            "title": "t",
                            "isDraft": False,
                            "mergeStateStatus": "CLEAN",
                            "reviewDecision": None,
                            "headRefName": _HEAD_REF,
                        }
                    ],
                    "pageInfo": {"hasNextPage": False},
                }
            }
        }

    monkeypatch.setattr(transport, "_graphql", _fake_graphql)
    result = transport.fetch_open_pr_summaries("o/r")
    assert len(recorded_queries) == 1
    query = recorded_queries[0]
    for forbidden in ("files(", "contexts(", "reviewThreads(", "comments("):
        assert forbidden not in query
    assert "first: 50" in query or "first:50" in query
    assert "OPEN" in query
    assert result[0]["headRefName"] == _HEAD_REF


def test_graphql_error_text_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_504(*args: Any, **kwargs: Any) -> Any:
        url = "https://api.github.com/graphql"
        raise urllib.error.HTTPError(
            url,
            504,
            "Gateway Time-out",
            {},
            io.BytesIO(
                b"<!DOCTYPE html><html><head><title>Unicorn! GitHub</title></head>"
                b"<body>" + b"x" * 5000 + b"</body></html>"
            ),
        )

    monkeypatch.setattr(urllib.request, "urlopen", _raise_504)
    with pytest.raises(GitHubApiError) as exc_info:
        graphql("{ viewer { login } }", {}, token="t")
    msg = str(exc_info.value)
    assert "504" in msg
    assert "Unicorn! GitHub" in msg
    assert len(msg) < 300
    assert "<!DOCTYPE" not in msg
    assert exc_info.value.status_code == 504
