# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway's ``pr_heads`` read for one branch asks GitHub for that head branch (OMN-26423).

A read that lists every pull request up to its limit and filters afterwards misses a branch whose pull request is older
than the newest ``limit`` of them. The transport here behaves as GitHub's list endpoint does for the parameters the read
sends: newest first, paged, and narrowed by ``head`` only when it is spelled ``owner:branch``.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from omnimarket.models.model_github_gateway_io import MAX_LIST_LIMIT
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelPrHeadsResult,
)
from tests.nodes.node_github_repo_gateway_effect.recorded_transport import (
    REPO,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
    json_response,
    pull_request,
)

pytestmark = pytest.mark.unit

_OWNER = REPO.split("/", 1)[0]
_BRANCH = "omn-26423-the-oldest-branch"
_PR_COUNT = 400


class _PullsEndpoint:
    """``GET /repos/{o}/{r}/pulls`` over pull requests #1 (oldest) to #400, each on its own branch."""

    def __init__(self) -> None:
        self.pulls = [
            {
                **pull_request(number, body=""),
                "state": "closed",
                "head": {
                    "ref": _BRANCH if number == 1 else f"other-{number}",
                    "sha": f"{number:040x}",
                },
            }
            for number in range(_PR_COUNT, 0, -1)
        ]

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        url = urlsplit(request.path)
        assert (request.method, url.path) == ("GET", f"/repos/{REPO}/pulls")
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        owner, colon, ref = query.get("head", "").partition(":")
        matching = [
            pr
            for pr in self.pulls
            if not colon or (owner == _OWNER and pr["head"]["ref"] == ref)
        ]
        per_page = min(int(query["per_page"]), 100)
        page = int(query.get("page", "1"))
        next_path = None
        if page * per_page < len(matching):
            next_path = f"{url.path}?{urlencode({**query, 'page': page + 1})}"
        return json_response(
            list(matching[(page - 1) * per_page : page * per_page]),
            next_path=next_path,
        )


def _pr_heads(**kw: object) -> ModelPrHeadsResult:
    request = ModelGithubGatewayRequest.model_validate(
        {
            "operation": EnumGithubGatewayOperation.PR_HEADS,
            "repo": REPO,
            "limit": MAX_LIST_LIMIT,
            **kw,
        }
    )
    result = dispatch(request, _PullsEndpoint())
    assert isinstance(result, ModelPrHeadsResult)
    return result


def test_pr_heads_finds_a_branch_older_than_the_newest_three_hundred() -> None:
    result = _pr_heads(branch=_BRANCH)

    assert [(pr.number, pr.head_ref) for pr in result.prs] == [(1, _BRANCH)]
    assert result.truncated is False


def test_pr_heads_of_a_branch_with_no_pull_request_is_a_complete_empty_answer() -> None:
    result = _pr_heads(branch="omn-26423-never-pushed")

    assert result.prs == []
    assert result.truncated is False


def test_pr_heads_without_a_branch_is_still_cut_at_its_limit() -> None:
    result = _pr_heads()

    assert len(result.prs) == MAX_LIST_LIMIT
    assert result.truncated is True
