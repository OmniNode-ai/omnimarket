# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from unittest.mock import Mock

import pytest

from omnimarket.github_landing.model_github_http_exchange import ModelGithubHttpResponse
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
)
from omnimarket.models.model_pr_changed_paths import ModelPrChangedPathsResult
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch

pytestmark = pytest.mark.unit
REQ = ModelGithubGatewayRequest(
    operation=EnumGithubGatewayOperation.PR_CHANGED_PATHS,
    repo="org/repo",
    pr_number=7,
    branch="dev",
    head_sha="a" * 40,
)


def subject(head: str = "a", base: str = "b") -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(
        status=200,
        headers={},
        body={
            "number": 7,
            "head": {"sha": head * 40},
            "base": {"ref": "dev", "sha": base * 40, "repo": {"full_name": "org/repo"}},
            "changed_files": 2,
        },
    )


def page(name: str, more: bool = False) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(
        status=200,
        headers={
            "Link": '<https://api.github.com/repos/org/repo/pulls/7/files?per_page=100&page=2>; rel="next"'
        }
        if more
        else {},
        body={"value": [{"filename": name}]},
    )


@pytest.mark.parametrize(
    ("final", "reason"),
    [
        (subject(), None),
        (subject("c"), "subject_changed"),
        (subject(base="d"), "subject_changed"),
    ],
)
def test_scope(final: ModelGithubHttpResponse, reason: str | None) -> None:
    port = Mock()
    port.send_sync.side_effect = [subject(), page("first", True), page("last"), final]
    answer = dispatch(REQ, port)
    assert isinstance(answer, ModelPrChangedPathsResult)
    assert answer.refusal == reason
    assert answer.paths == (() if reason else ("first", "last"))
    assert port.send_sync.call_count == 4


def test_short_page_is_a_refusal() -> None:
    port = Mock()
    port.send_sync.side_effect = [subject(), page("only")]
    answer = dispatch(REQ, port)
    assert isinstance(answer, ModelPrChangedPathsResult)
    assert answer.refusal == "paths_incomplete"
    assert not answer.paths


@pytest.mark.parametrize("second", [page("first"), page("middle", True)])
def test_duplicate_or_more_than_declared_is_incomplete(
    second: ModelGithubHttpResponse,
) -> None:
    port = Mock()
    port.send_sync.side_effect = [subject(), page("first", True), second]
    result = dispatch(REQ, port)
    assert isinstance(result, ModelPrChangedPathsResult)
    assert result.refusal == "paths_incomplete"
    assert not result.paths


@pytest.mark.parametrize(
    "url",
    [
        "https://api.github.com/repos/org/repo/pulls/8/files?page=2",
        "https://other.invalid/repos/org/repo/pulls/7/files?page=2",
    ],
)
def test_scope_change_is_refused_before_following_link(url: str) -> None:
    port = Mock()
    altered = page("first").model_copy(
        update={"headers": {"Link": f'<{url}>; rel="next"'}}
    )
    port.send_sync.side_effect = [subject(), altered]
    result = dispatch(REQ, port)
    assert isinstance(result, ModelPrChangedPathsResult)
    assert result.refusal == "paths_incomplete"
    assert port.send_sync.call_count == 2
