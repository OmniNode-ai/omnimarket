# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23962: a cache-only job-log miss is a completed read with a typed result.

The filler probes the cache once per job per pass, so a miss is an ordinary
answer: the gateway raises nothing for it, and both the filler's readers and
``onex scm job-log`` read it as a miss, not as a 404. A live read that fails
stays an error.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import SecretStr, TypeAdapter

from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    GithubCredential,
)
from omnimarket.handlers.scm.scm_cli import scm_group
from omnimarket.models.github_landing.model_transport_error import GitHubTransportError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelGithubGatewayResponse,
    require_found,
)
from omnimarket.nodes.node_github_repo_gateway_effect.handlers import (
    handler_github_repo_gateway as gateway,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers import adapter_job_log_readers
from omnimarket.nodes.node_job_log_filler_effect.protocols.protocol_job_log_reader import (
    JobLogCacheMissError,
    JobLogNotFoundError,
)
from tests.nodes.node_github_repo_gateway_effect.recorded_transport import (
    BytesExchange,
    RecordedGatewayTransport,
    get,
)

pytestmark = pytest.mark.unit
REPO = "OmniNode-ai/omnimarket"
JOB = 129091071572


def _request(**fields: object) -> ModelGithubGatewayRequest:
    return ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.JOB_LOG_TAIL,
        repo=REPO,
        job_id=JOB,
        **fields,
    )


def _cache_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra_lines: str
) -> None:
    overlay = tmp_path / "github_job_logs"
    overlay.mkdir()
    lines = [f"root: {tmp_path / 'bytes'}", *extra_lines]
    (overlay / "overlay.yaml").write_text("\n".join(lines) + "\n")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))


def _answer(request: ModelGithubGatewayRequest) -> GithubGatewayResult:
    """The gateway handler's completed event, read back over its wire form."""
    output = asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))
    (event,) = output.events
    assert isinstance(event, ModelGithubGatewayResponse)
    return ModelGithubGatewayResponse.model_validate_json(
        event.model_dump_json()
    ).result


def test_a_cache_only_miss_completes_with_a_typed_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache_at(tmp_path, monkeypatch)

    async def forbidden(*_args: object) -> None:
        pytest.fail("a cache-only read resolved a GitHub credential")

    monkeypatch.setattr(gateway, "resolve_read_credential_async", forbidden)
    result = _answer(_request(cache_only=True))

    assert result.operation == "not_cached"
    wire = result.model_dump(mode="json")
    assert wire["outcome"] == "not_cached"
    assert wire["requested_operation"] == "job_log_tail"
    assert (wire["repo"], wire["job_id"]) == (REPO, JOB)
    assert wire["detail"].startswith("JOB-LOG-CACHE-MISS")
    assert require_found(result) is result
    assert TypeAdapter(GithubGatewayResult).validate_python(wire) == result


def test_a_live_read_that_fails_stays_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache_at(tmp_path, monkeypatch)
    transport = RecordedGatewayTransport(
        [
            BytesExchange(
                get(f"/repos/{REPO}/actions/jobs/{JOB}/logs"),
                502,
                b"bad gateway",
                64 * 1024 * 1024,
                "window",
            )
        ]
    )

    async def token(_operation: str, _repo: str) -> GithubCredential:
        return GithubCredential(
            SecretStr("token-not-printed"), EnumGithubIdentity.APP, "test"
        )

    monkeypatch.setattr(gateway, "resolve_read_credential_async", token)
    monkeypatch.setattr(gateway, "RealGitHubReadTransport", lambda _token: transport)

    with pytest.raises(GitHubTransportError, match="HTTP 502"):
        _answer(_request())


def test_the_fillers_in_process_reader_reads_it_as_a_miss(tmp_path: Path) -> None:
    reader = adapter_job_log_readers.InMemoryJobLogReader(
        tmp_path / "bytes", ttl_seconds=86400, tail_bytes=4096
    )

    with pytest.raises(JobLogCacheMissError, match="JOB-LOG-CACHE-MISS"):
        reader.read(REPO, JOB, cache_only=True)
    assert reader.probe_many([(REPO, JOB, None)]) == {JOB: None}


def test_the_fillers_bus_reader_reads_it_as_a_miss_and_not_a_404(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache_at(tmp_path, monkeypatch)
    answered = _answer(_request(cache_only=True))
    monkeypatch.setattr(
        adapter_job_log_readers,
        "read_over_bus",
        lambda _request, **_kwargs: require_found(answered),
    )
    reader = adapter_job_log_readers.BusJobLogReader(
        lane="dev", timeout_seconds=3, tail_bytes=4096
    )
    monkeypatch.setenv(adapter_job_log_readers.GATEWAY_BUS_LANE_ENV, "dev")

    with pytest.raises(JobLogCacheMissError, match="JOB-LOG-CACHE-MISS") as miss:
        reader.read(REPO, JOB, cache_only=True)
    assert not isinstance(miss.value, JobLogNotFoundError)


def test_scm_job_log_answers_not_cached_for_the_typed_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache_at(tmp_path, monkeypatch, "lane_miss_fill_max: 0")
    result = CliRunner().invoke(
        scm_group,
        [
            "job-log",
            REPO,
            "--job-id",
            str(JOB),
            "--bus",
            "inmemory",
            "--timeout-s",
            "3",
        ],
    )

    assert result.exit_code == 1, result.output
    answer = json.loads(result.output)
    assert answer["outcome"] == "failed"
    assert answer["result"]["status"] == "not_cached"
    # The cause is the gateway's completed typed result, not a raised fault or a 404.
    cause = answer["result"]["cause"]
    assert '"operation": "not_cached"' in cause
    assert "not_found" not in cause
