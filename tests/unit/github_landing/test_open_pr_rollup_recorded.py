# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open pull request reader keeps the check results of an answer (OMN-28405).

The answers are recorded in the shape GitHub gives; the names in them are invented. The live
read of the same rule runs in the nightly suite and blocks no merge.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from omnimarket.handlers.github_pr_graphql import PR_GRAPHQL_QUERY
from omnimarket.nodes.node_merge_sweep_compute.adapter_github_http import (
    GitHubHttpClient,
)

pytestmark = pytest.mark.unit

_CONTEXTS: list[dict[str, Any]] = [
    {
        "__typename": "CheckRun",
        "name": "unit",
        "status": "COMPLETED",
        "conclusion": "success",
        "detailsUrl": "https://example.invalid/unit",
    },
    {
        "__typename": "StatusContext",
        "context": "deploy",
        "state": "PENDING",
        "description": "",
        "targetUrl": "https://example.invalid/deploy",
    },
]


def _read(monkeypatch: pytest.MonkeyPatch, rollup: dict[str, Any] | None) -> Any:
    """The check results of the one open pull request in a recorded answer."""
    answer = {
        "repository": {
            "pullRequests": {
                "nodes": [
                    {
                        "number": 7,
                        "labels": {"nodes": []},
                        "statusCheckRollup": {
                            "nodes": [{"commit": {"statusCheckRollup": rollup}}]
                        },
                        "reviewThreads": {"nodes": []},
                        "files": {"nodes": []},
                    }
                ],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            }
        }
    }
    client = GitHubHttpClient("not-a-real-token")
    monkeypatch.setattr(client, "_graphql", lambda *_: answer)
    (pr,) = client.fetch_open_prs("example/example")
    return pr["statusCheckRollup"]


def test_rollup_of_a_recorded_answer_keeps_both_kinds_of_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rollup = _read(
        monkeypatch, {"contexts": {"totalCount": len(_CONTEXTS), "nodes": _CONTEXTS}}
    )

    assert [c.get("name") or c.get("context") for c in rollup] == ["unit", "deploy"]
    assert [c["conclusion"] for c in rollup] == ["SUCCESS", "PENDING"]
    assert all(c["isRequired"] is True for c in rollup)


@pytest.mark.parametrize(
    "rollup", [None, {}, {"contexts": {}}, {"contexts": {"nodes": []}}]
)
def test_rollup_is_empty_when_the_answer_holds_no_check(
    monkeypatch: pytest.MonkeyPatch, rollup: dict[str, Any] | None
) -> None:
    assert _read(monkeypatch, rollup) == []


def test_rollup_query_asks_for_the_checks_inside_nodes() -> None:
    """OMN-9563: GitHub refuses the fragments when they stand outside ``nodes``."""
    asked = re.search(
        r"contexts\(first: \d+\) \{\s*nodes \{(.*)", PR_GRAPHQL_QUERY, re.S
    )

    assert asked is not None
    assert "... on CheckRun" in asked[1]
    assert "... on StatusContext" in asked[1]


def test_rollup_query_asks_for_a_page_github_can_answer() -> None:
    """A page of 100 open pull requests, with their checks, ends in HTTP 504 on a busy repository."""
    asked = re.search(r"pullRequests\([^)]*?first: (\d+)", PR_GRAPHQL_QUERY)

    assert asked is not None
    assert int(asked[1]) <= 25
