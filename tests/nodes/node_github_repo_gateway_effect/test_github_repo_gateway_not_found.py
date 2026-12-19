# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27042: an expected 404 read is a typed not_found result, never a handler_error.

A job log that is not cached, a run that is gone and a workflow that does not exist are
answers, not outages. The gateway terminalizes them on read-completed with
``outcome=not_found`` and the HTTP status; it raises only for transport failures and 5xx.
"""

from __future__ import annotations

import asyncio
from typing import cast

import pytest
from pydantic import SecretStr

from omnimarket.github_landing.github_landing_requests import (
    run_jobs_request,
    workflow_runs_request,
)
from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    GithubCredential,
)
from omnimarket.models.github_landing.model_transport_error import GitHubTransportError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelGithubGatewayResponse,
    ModelNotFoundResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.handlers import (
    handler_github_repo_gateway as gateway,
)
from tests.nodes.node_github_repo_gateway_effect.recorded_transport import (
    BytesExchange,
    JsonExchange,
    RecordedGatewayTransport,
    get,
    json_response,
)

pytestmark = pytest.mark.unit
REPO = "OmniNode-ai/omnimarket"
JOB = 129091071572
RUN = 4242
LOG_PATH = f"/repos/{REPO}/actions/jobs/{JOB}/logs"
NOT_FOUND = b'{"message":"Not Found"}'


def _wire(monkeypatch, tmp_path, transport: RecordedGatewayTransport) -> None:
    overlay = tmp_path / "github_job_logs"
    overlay.mkdir()
    (overlay / "overlay.yaml").write_text(f"root: {tmp_path / 'bytes'}\n")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))

    async def token(_operation: str, _repo: str) -> GithubCredential:
        return GithubCredential(
            SecretStr("token-not-printed"), EnumGithubIdentity.APP, "test"
        )

    monkeypatch.setattr(gateway, "resolve_read_credential_async", token)
    monkeypatch.setattr(gateway, "RealGitHubReadTransport", lambda _token: transport)


def _terminal(request: ModelGithubGatewayRequest) -> ModelNotFoundResult:
    output = asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))
    result = cast(ModelGithubGatewayResponse, output.events[0]).result
    assert isinstance(result, ModelNotFoundResult)
    return result


def test_job_log_404_terminalizes_not_found_with_status(tmp_path, monkeypatch):
    transport = RecordedGatewayTransport(
        [
            BytesExchange(get(LOG_PATH), 404, NOT_FOUND, 64 * 1024 * 1024, "window"),
            # OMN-27139: a 404 is checked against the run ids of the repo; this is none.
            JsonExchange(
                run_jobs_request(REPO, JOB),
                json_response({"message": "Not Found"}, status=404),
            ),
        ]
    )
    _wire(monkeypatch, tmp_path, transport)
    result = _terminal(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.JOB_LOG_TAIL, repo=REPO, job_id=JOB
        )
    )
    assert (result.outcome, result.http_status) == ("not_found", 404)
    assert result.requested_operation == "job_log_tail"
    assert str(JOB) in result.name


def test_run_jobs_404_terminalizes_not_found_with_status(tmp_path, monkeypatch):
    transport = RecordedGatewayTransport(
        [
            JsonExchange(
                run_jobs_request(REPO, RUN),
                json_response({"message": "Not Found"}, status=404),
            )
        ]
    )
    _wire(monkeypatch, tmp_path, transport)
    result = _terminal(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.RUN_JOBS, repo=REPO, run_id=RUN
        )
    )
    assert (result.outcome, result.http_status) == ("not_found", 404)
    assert str(RUN) in result.name


def test_workflow_404_terminalizes_not_found_naming_the_workflow(tmp_path, monkeypatch):
    transport = RecordedGatewayTransport(
        [
            JsonExchange(
                workflow_runs_request(REPO, per_page=30, workflow="gone.yml"),
                json_response({"message": "Not Found"}, status=404),
            )
        ]
    )
    _wire(monkeypatch, tmp_path, transport)
    result = _terminal(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.WORKFLOW_RUNS,
            repo=REPO,
            workflow="gone.yml",
        )
    )
    assert (result.outcome, result.http_status, result.name) == (
        "not_found",
        404,
        "gone.yml",
    )


def test_5xx_still_raises_so_an_outage_is_still_an_error(tmp_path, monkeypatch):
    transport = RecordedGatewayTransport(
        [
            JsonExchange(
                run_jobs_request(REPO, RUN),
                json_response({"message": "Bad Gateway"}, status=502),
            )
        ]
    )
    _wire(monkeypatch, tmp_path, transport)
    with pytest.raises(GitHubTransportError, match="HTTP 502"):
        asyncio.run(
            gateway.HandlerGithubRepoGatewayEffect().handle(
                ModelGithubGatewayRequest(
                    operation=EnumGithubGatewayOperation.RUN_JOBS,
                    repo=REPO,
                    run_id=RUN,
                )
            )
        )
