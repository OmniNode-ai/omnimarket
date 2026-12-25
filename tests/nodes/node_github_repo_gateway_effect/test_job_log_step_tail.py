# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27139: a named step read with ``tail_bytes`` returns the step's last bytes.

A red-head diagnosis needs the end of the failing step. ``step`` plus ``tail_bytes``
used to be accepted and the reply was the first ``length_bytes`` of the step (the file
list), because the window never looked at ``tail_bytes``. A job log ends with the
service-container dump, so the end of the whole log is no help either.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.github_landing.github_landing_transport import JobLogWindow
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubBytesResponse,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    GithubCredential,
)
from omnimarket.models.github_landing.model_transport_error import GitHubTransportError
from omnimarket.models.model_github_gateway_io import (
    MAX_LOG_TAIL_BYTES,
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
)
from omnimarket.nodes.node_github_repo_gateway_effect import read_operations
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
JOB_ID = 150507698225
RUN_ID = 48935173464
STEP = "Run pytest (full suite)"
TAIL = 4096


def _line(second: str, text: str) -> bytes:
    return f"2026-12-12T07:{second}.1234567Z {text}\n".encode()


def _step_body() -> bytes:
    """About 1 MB of step lines at 07:05, each numbered so the end is identifiable."""
    return b"".join(
        _line("05:00", f"tests/file_{n:06d}.py::test_ok PASSED") for n in range(20000)
    )


LOG = (
    _line("00:00", "Set up job")
    + _step_body()
    + _line("27:00", "FAILED tests/unit/test_the_end.py::test_x")
    + b"".join(
        _line("30:00", f"postgres service container line {n}") for n in range(50)
    )
)
STEP_REGION = LOG[len(_line("00:00", "Set up job")) : LOG.index(b"2026-12-12T07:30:00")]


def _job_body(job_id: int) -> dict[str, object]:
    return {
        "id": job_id,
        "steps": [
            {
                "name": "Set up job",
                "status": "completed",
                "conclusion": "success",
                "number": 1,
                "started_at": "2026-12-12T07:00:00Z",
                "completed_at": "2026-12-12T07:00:00Z",
            },
            {
                "name": STEP,
                "status": "completed",
                "conclusion": "failure",
                "number": 2,
                "started_at": "2026-12-12T07:05:00Z",
                "completed_at": "2026-12-12T07:27:00Z",
            },
        ],
    }


class _LogTransport:
    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        assert request.path == f"/repos/{REPO}/actions/jobs/{JOB_ID}"
        return json_response(_job_body(JOB_ID))

    def send_bytes_window_sync(
        self, request: ModelGithubHttpRequest, *, window: JobLogWindow
    ) -> ModelGithubBytesResponse:
        for at in range(0, len(LOG), 8192):
            window.feed(LOG[at : at + 8192])
        window.close(complete=True)
        return ModelGithubBytesResponse(
            status=200,
            headers={},
            content=window.kept,
            total_bytes=len(LOG),
            over_limit=False,
            keep="window",
        )


def _request(**given: object) -> ModelGithubGatewayRequest:
    return ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.JOB_LOG_TAIL,
        repo=REPO,
        job_id=JOB_ID,
        **given,
    )


def test_step_with_tail_bytes_returns_the_last_bytes_of_the_step() -> None:
    assert len(STEP_REGION) > 1_000_000
    result = read_operations.read_job_log_tail(
        _LogTransport(), _request(step=STEP, tail_bytes=TAIL)
    )
    assert result.text.encode() == STEP_REGION[-TAIL:]
    assert result.text.rstrip().endswith("FAILED tests/unit/test_the_end.py::test_x")
    assert "postgres service container" not in result.text
    assert result.truncated is True
    assert result.next_offset is None
    assert result.region_end - result.start_offset == TAIL
    assert result.start_offset == result.region_end - TAIL


def test_step_without_tail_bytes_still_starts_at_the_step_head() -> None:
    result = read_operations.read_job_log_tail(_LogTransport(), _request(step=STEP))
    assert result.text.encode() == STEP_REGION[: len(result.text.encode())]
    assert result.start_offset == result.region_start


def test_step_with_tail_bytes_and_offset_keeps_the_offset_window() -> None:
    result = read_operations.read_job_log_tail(
        _LogTransport(), _request(step=STEP, tail_bytes=TAIL, offset_bytes=0)
    )
    assert result.text.encode() == STEP_REGION[: len(result.text.encode())]


def test_a_step_shorter_than_tail_bytes_returns_the_whole_step() -> None:
    class Short(_LogTransport):
        def send_bytes_window_sync(
            self, request: ModelGithubHttpRequest, *, window: JobLogWindow
        ) -> ModelGithubBytesResponse:
            window.feed(_line("00:00", "Set up job") + _line("05:00", "only line"))
            window.close(complete=True)
            return ModelGithubBytesResponse(
                status=200,
                headers={},
                content=window.kept,
                total_bytes=50,
                over_limit=False,
                keep="window",
            )

    result = read_operations.read_job_log_tail(
        Short(), _request(step=STEP, tail_bytes=TAIL)
    )
    assert result.text.endswith("only line\n")
    assert result.truncated is False


def test_tail_bytes_above_the_gateway_limit_is_refused_with_the_limit() -> None:
    with pytest.raises(ValidationError) as refusal:
        _request(step=STEP, tail_bytes=MAX_LOG_TAIL_BYTES + 1)
    assert str(MAX_LOG_TAIL_BYTES) == "65536"
    assert "65536" in str(refusal.value)


def test_window_tail_keeps_only_the_last_bytes_of_a_started_region() -> None:
    window = JobLogWindow(
        start=0,
        length=10,
        step_bounds=(
            datetime(2026, 12, 12, 7, 5, tzinfo=UTC),
            datetime(2026, 12, 12, 7, 6, tzinfo=UTC),
        ),
        tail=True,
    )
    window.feed(_line("05:00", "alpha") + _line("05:30", "omega"))
    window.close(complete=True)
    assert window.kept == b"o.1234567Z omega\n"[-10:]


def test_step_with_tail_bytes_and_length_bytes_is_refused() -> None:
    with pytest.raises(ValidationError, match="not both"):
        _request(step=STEP, tail_bytes=TAIL, length_bytes=TAIL)


def _handler_request(monkeypatch, tmp_path, transport) -> ModelGithubGatewayRequest:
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
        operation=EnumGithubGatewayOperation.JOB_LOG_FILL,
        repo=REPO,
        job_id=RUN_ID,
        step=STEP,
        tail_bytes=TAIL,
    )


def _run_id_exchanges(
    jobs: list[dict[str, object]],
) -> list[JsonExchange | BytesExchange]:
    # A step read asks for the job's steps first: GitHub answers 404 to a run id.
    return [
        JsonExchange(
            get(f"/repos/{REPO}/actions/jobs/{RUN_ID}"),
            json_response({"message": "Not Found"}, status=404),
        ),
        JsonExchange(
            get(
                f"/repos/{REPO}/actions/runs/{RUN_ID}/jobs?filter=all&per_page=100&page=1"
            ),
            json_response({"total_count": len(jobs), "jobs": jobs}),
        ),
    ]


def test_run_id_with_one_failed_job_reads_that_jobs_step_tail(
    tmp_path, monkeypatch
) -> None:
    jobs = [
        run_job(111, attempt=1, conclusion="success"),
        run_job(JOB_ID, attempt=1, conclusion="failure"),
    ]
    transport = RecordedGatewayTransport(
        [
            *_run_id_exchanges(jobs),
            JsonExchange(
                get(f"/repos/{REPO}/actions/jobs/{JOB_ID}"),
                json_response(_job_body(JOB_ID)),
            ),
            BytesExchange(
                get(f"/repos/{REPO}/actions/jobs/{JOB_ID}/logs"),
                200,
                LOG,
                64 * 1024 * 1024,
                "window",
            ),
        ]
    )
    request = _handler_request(monkeypatch, tmp_path, transport)
    output = asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))
    result = output.events[0].result
    assert result.job_id == JOB_ID
    assert result.text.encode() == STEP_REGION[-TAIL:]


def test_run_id_with_two_failed_jobs_still_lists_them(tmp_path, monkeypatch) -> None:
    jobs = [
        run_job(111, attempt=1, conclusion="failure"),
        run_job(JOB_ID, attempt=1, conclusion="failure"),
    ]
    transport = RecordedGatewayTransport(_run_id_exchanges(jobs))
    request = _handler_request(monkeypatch, tmp_path, transport)
    with pytest.raises(GitHubTransportError) as refusal:
        asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))
    assert str(refusal.value) == f"this is a run id; its jobs are: 111, {JOB_ID}"
