# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27139: a job-log 404 on a run id names the run's jobs instead of "not cached".

red_facts rows carry run ids; ``job-log`` with one answered ``job log not cached:
HTTP 404``, which lanes read as an unreadable log. A 404 on an id that is a run id of
the repo now answers ``this is a run id; its jobs are: <ids>``. A 404 on an id that is
no run's id keeps the old message.
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    GithubCredential,
)
from omnimarket.models.github_landing.model_transport_error import GitHubTransportError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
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
    run_job,
)

pytestmark = pytest.mark.unit
REPO = "OmniNode-ai/omnimarket"
RUN_ID = 46802802764
JOBS = (143193250694, 143193250695)
UNKNOWN_ID = 999
LOG_PATH = "/repos/{repo}/actions/jobs/{id}/logs"
JOBS_PATH = "/repos/{repo}/actions/runs/{id}/jobs?filter=all&per_page=100&page=1"


def _transport(identifier: int, jobs_response) -> RecordedGatewayTransport:
    return RecordedGatewayTransport(
        [
            BytesExchange(
                get(LOG_PATH.format(repo=REPO, id=identifier)),
                404,
                b"Not Found",
                64 * 1024 * 1024,
                "window",
            ),
            JsonExchange(
                get(JOBS_PATH.format(repo=REPO, id=identifier)), jobs_response
            ),
        ]
    )


def _request(tmp_path, monkeypatch, transport, identifier: int):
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
    return ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.JOB_LOG_FILL, repo=REPO, job_id=identifier
    )


def _read(tmp_path, monkeypatch, transport, identifier: int) -> GitHubTransportError:
    request = _request(tmp_path, monkeypatch, transport, identifier)
    with pytest.raises(GitHubTransportError) as refusal:
        asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))
    transport.assert_drained()
    return refusal.value


def test_run_id_404_answers_the_runs_job_ids(tmp_path, monkeypatch) -> None:
    jobs = [run_job(job, attempt=1, conclusion="failure") for job in JOBS]
    error = _read(
        tmp_path,
        monkeypatch,
        _transport(RUN_ID, json_response({"total_count": 2, "jobs": jobs})),
        RUN_ID,
    )
    assert str(error) == f"this is a run id; its jobs are: {JOBS[0]}, {JOBS[1]}"


def test_404_on_an_id_that_is_no_run_stays_a_typed_not_found(
    tmp_path, monkeypatch
) -> None:
    transport = _transport(
        UNKNOWN_ID, json_response({"message": "Not Found"}, status=404)
    )
    request = _request(tmp_path, monkeypatch, transport, UNKNOWN_ID)
    output = asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))
    result = output.events[0].result
    assert isinstance(result, ModelNotFoundResult)
    assert result.http_status == 404
    transport.assert_drained()
