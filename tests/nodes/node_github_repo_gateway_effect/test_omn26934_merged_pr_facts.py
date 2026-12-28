# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26934 -- the merged_pr read judges the answer's identity and raw facts."""

from __future__ import annotations

import pytest

from omnimarket.models.github_landing.model_transport_error import GitHubTransportError
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from tests.nodes.node_github_repo_gateway_effect.recorded_transport import (
    REPO,
    JsonExchange,
    RecordedGatewayTransport,
    get,
    json_response,
    pull_request,
)

pytestmark = pytest.mark.unit

_SHA = "3" * 40
_MISSING = object()


def _read(
    *,
    number: int = 4155,
    raw_number: object = None,
    detail: dict[str, object] | None = None,
    **fields: object,
) -> tuple[ModelMergedPrResult | Exception, RecordedGatewayTransport]:
    body: dict[str, object] = {
        **pull_request(number, body=""),
        "state": "closed",
        "merged": True,
        "merge_commit_sha": _SHA,
        **fields,
        **({} if raw_number is None else {"number": raw_number}),
    }
    body = {key: value for key, value in body.items() if value is not _MISSING}
    transport = RecordedGatewayTransport(
        [JsonExchange(get(f"/repos/{REPO}/pulls/{number}"), json_response(body))]
    )
    if detail is not None:
        transport.pr_details[(REPO, number)] = detail
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.MERGED_PR, repo=REPO, pr_number=number
    )
    try:
        result = dispatch(request, transport)
    except GitHubTransportError as exc:
        return exc, transport
    assert isinstance(result, ModelMergedPrResult)
    return result, transport


def _base(full_name: str) -> dict[str, object]:
    return {"ref": "dev", "repo": {"full_name": full_name}}


@pytest.mark.parametrize(
    ("fields", "state", "merged"),
    [
        pytest.param({}, "MERGED", True, id="closed-merged"),
        pytest.param({"merged": False}, "CLOSED", False, id="closed-unmerged"),
        pytest.param({"merged": False, "state": "open"}, "OPEN", False, id="open"),
        pytest.param({"base": _base(REPO.upper())}, "MERGED", True, id="capitals"),
        pytest.param(
            {"head": {"ref": "x", "sha": _SHA, "repo": {"full_name": "a/fork"}}},
            "MERGED",
            True,
            id="from-a-fork",
        ),
    ],
)
def test_a_right_answer_is_read(
    fields: dict[str, object], state: str, merged: bool
) -> None:
    result, _ = _read(**fields)
    assert isinstance(result, ModelMergedPrResult), result
    assert (result.state, result.merged) == (state, merged)


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"merged": "false"}, id="merged-as-text"),
        pytest.param({"merged": 1}, id="merged-as-number"),
        pytest.param({"merged": _MISSING}, id="merged-missing"),
        pytest.param({"state": "open"}, id="open-with-true"),
        pytest.param({"state": "draft", "merged": False}, id="unknown-state"),
        pytest.param({"state": _MISSING, "merged": False}, id="state-missing"),
        pytest.param({"raw_number": 4156}, id="other-number"),
        pytest.param({"raw_number": _MISSING}, id="number-missing"),
        pytest.param({"raw_number": "4155"}, id="number-as-text"),
        pytest.param({"base": _base("OmniNode-ai/another")}, id="other-base-repo"),
        pytest.param({"base": {"ref": "dev"}}, id="base-repo-missing"),
    ],
)
def test_a_wrong_answer_is_a_read_error(fields: dict[str, object]) -> None:
    result, transport = _read(
        detail={"mergeCommitOid": _SHA}, merge_commit_sha=_MISSING, **fields
    )
    assert isinstance(result, GitHubTransportError), result
    assert transport.pr_detail_reads == []


def test_a_true_number_is_not_the_number_one() -> None:
    result, _ = _read(number=1, raw_number=True)
    assert isinstance(result, GitHubTransportError), result
