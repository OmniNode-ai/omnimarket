# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26674: a quota refusal is a typed rate_limited result, not a fault.

HTTP 429, and HTTP 403 with ``x-ratelimit-remaining: 0`` or a ``retry-after`` header, answer
``rate_limited`` carrying ``retry_after_seconds`` and ``remaining``, for JSON reads and job-log
reads. A plain 403 and a 5xx still raise.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubBytesResponse,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.github_landing.model_transport_error import (
    GitHubRateLimitedError,
    GitHubTransportError,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelRateLimitedResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch_typed
from omnimarket.nodes.node_github_repo_gateway_effect.handlers.handler_github_repo_gateway import (
    JobLogCacheTransport,
)

pytestmark = pytest.mark.unit
REPO = "OmniNode-ai/omnimarket"


def _response(status: int, **headers: str) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(
        status=status, headers=dict(headers), body={"message": "refused"}
    )


class _Json:
    def __init__(self, response: ModelGithubHttpResponse) -> None:
        self.response = response

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        return self.response

    def send_bytes_window_sync(
        self, request: ModelGithubHttpRequest, *, window: object
    ) -> ModelGithubBytesResponse:
        return ModelGithubBytesResponse(
            status=self.response.status,
            headers=self.response.headers,
            content=b"refused",
            total_bytes=7,
            over_limit=False,
            keep="window",
        )


def _transport(response: ModelGithubHttpResponse) -> Any:
    return _Json(response)


def _runs() -> ModelGithubGatewayRequest:
    return ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.WORKFLOW_RUNS,
        repo=REPO,
        workflow="ci.yml",
    )


@pytest.mark.parametrize(
    ("response", "retry_after", "remaining"),
    [
        (_response(429, **{"retry-after": "37"}), 37, None),
        (_response(403, **{"x-ratelimit-remaining": "0"}), None, 0),
        (
            _response(403, **{"retry-after": "60", "x-ratelimit-remaining": "12"}),
            60,
            12,
        ),
    ],
)
def test_quota_refusal_on_a_json_read_is_a_typed_result(
    response, retry_after, remaining
):
    result = dispatch_typed(_runs(), _transport(response))
    assert isinstance(result, ModelRateLimitedResult)
    assert (result.outcome, result.http_status) == ("rate_limited", response.status)
    assert result.retry_after_seconds == retry_after
    assert result.remaining == remaining
    assert result.requested_operation == "workflow_runs"


@pytest.mark.parametrize(
    "response",
    [
        _response(429, **{"retry-after": "9"}),
        _response(403, **{"x-ratelimit-remaining": "0"}),
    ],
)
def test_quota_refusal_on_a_job_log_read_is_a_typed_result(response, tmp_path):
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.JOB_LOG_TAIL, repo=REPO, job_id=42
    )
    result = JobLogCacheTransport(tmp_path, _transport(response)).handle(request)
    assert isinstance(result, ModelRateLimitedResult)
    assert (result.outcome, result.http_status) == ("rate_limited", response.status)
    assert result.requested_operation == "job_log_tail"


def test_plain_403_on_a_job_log_read_still_raises(tmp_path):
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.JOB_LOG_TAIL, repo=REPO, job_id=42
    )
    with pytest.raises(GitHubTransportError):
        JobLogCacheTransport(tmp_path, _transport(_response(403))).handle(request)


@pytest.mark.parametrize(
    "response",
    [
        _response(403, **{"x-ratelimit-remaining": "4000"}),
        _response(500),
        _response(502),
    ],
)
def test_plain_403_and_5xx_still_raise(response):
    with pytest.raises(GitHubTransportError) as refusal:
        dispatch_typed(_runs(), _transport(response))
    assert not isinstance(refusal.value, GitHubRateLimitedError)
