# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Failed runs with no pull request are filled for the workflows the settings name (OMN-23032).

A scheduled or default-branch run has no pull request, so the watcher state never names it.
The overlay's ``scheduled_workflows`` does: the pass lists each workflow's newest failed runs
through the gateway's ``workflow_runs`` and ``run_jobs`` reads and fills their failed jobs'
logs, so a later cache-only read of one answers from the cache.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.scm.handler_gateway_read_client import GatewayReadError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelRunJob,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers import (
    adapter_job_log_readers,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_job_log_readers import (
    InMemoryJobLogReader,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.handler_job_log_filler import (
    HandlerJobLogFiller,
)
from omnimarket.nodes.node_job_log_filler_effect.models.model_job_log_filler import (
    EnumJobLogFillOutcome,
    EnumJobLogFillReason,
    EnumJobLogFillStatus,
    ModelJobLogFillRequest,
)
from tests.nodes.node_job_log_filler_effect.planted import (
    RED_JOB,
    RED_LOG,
    REPO,
    SUMMARY_JOB,
    overlay,
    transport_for,
    watcher_state,
)

pytestmark = pytest.mark.unit

WORKFLOW = "c13-customer-local-delegation.yml"
SCHEDULED_JOB = 128000000101
SECOND_JOB = 128000000102
PASSED_JOB = 128000000103
ENTRY = {
    "repo": REPO,
    "workflow": WORKFLOW,
    "default_branch": "dev",
    "max_runs": 2,
}
NO_PRS: dict[str, Any] = {"last_tick": "2026-11-07T22:49:59Z", "prs": {}}


def _run(run_id: int, event: str) -> ModelWorkflowRunSummary:
    return ModelWorkflowRunSummary(
        id=run_id,
        name="c13",
        workflow_id=1,
        head_branch="dev",
        head_sha="c" * 40,
        event=event,
        status="completed",
        conclusion="failure",
        run_number=run_id,
        run_attempt=1,
        created_at="2026-11-07T22:00:00Z",
        updated_at="2026-11-07T22:10:00Z",
        html_url="https://example.invalid/run",
    )


def _job(job_id: int, conclusion: str) -> ModelRunJob:
    return ModelRunJob(
        id=job_id,
        name=f"job-{job_id}",
        status="completed",
        conclusion=conclusion,
        run_attempt=1,
        completed_at="2026-11-07T22:09:00Z",
    )


class Gateway:
    """The gateway's two list reads, answered from planted runs; every request is kept."""

    def __init__(
        self,
        *jobs: ModelRunJob,
        event: str = "schedule",
        error: str | None = None,
    ) -> None:
        self.requests: list[ModelGithubGatewayRequest] = []
        self._jobs = list(jobs)
        self._event = event
        self._error = error

    def __call__(self, request: ModelGithubGatewayRequest) -> Any:
        self.requests.append(request)
        if self._error:
            raise GatewayReadError(self._error)
        if request.operation is EnumGithubGatewayOperation.WORKFLOW_RUNS:
            return ModelWorkflowRunsResult(
                repo=request.repo, truncated=False, runs=[_run(7, self._event)]
            )
        assert request.run_id == 7
        return ModelRunJobsResult(
            repo=request.repo, run_id=7, truncated=False, jobs=self._jobs
        )


def _reader(tmp_path: Path, *jobs: int) -> InMemoryJobLogReader:
    transport = transport_for(*jobs)
    return InMemoryJobLogReader(
        tmp_path / "job-logs",
        ttl_seconds=86400,
        tail_bytes=4096,
        transport_factory=lambda: transport,
    )


def _handler(
    reader: InMemoryJobLogReader,
    gateway: Gateway,
    state: dict[str, Any] = NO_PRS,
    **changes: object,
) -> HandlerJobLogFiller:
    changes.setdefault("scheduled_workflows", (ENTRY,))
    return HandlerJobLogFiller(
        overlay=overlay(**changes),
        reader_factory=lambda _p: reader,
        state_reader=lambda: state,
        gateway_reader=gateway,
    )


def test_scheduled_run_filled_so_a_later_cache_only_read_hits(tmp_path: Path) -> None:
    reader = _reader(tmp_path, SCHEDULED_JOB)
    gateway = Gateway(_job(SCHEDULED_JOB, "failure"), _job(PASSED_JOB, "success"))
    handler = _handler(reader, gateway)

    result = handler.fill(ModelJobLogFillRequest())

    assert result.status is EnumJobLogFillStatus.COMPLETED
    assert (result.considered, result.filled) == (1, 1)
    run = result.items[0].run
    assert (run.job_id, run.run_id, run.pr_number) == (SCHEDULED_JOB, 7, None)
    assert run.reason is EnumJobLogFillReason.SCHEDULED
    listed, jobs = gateway.requests
    assert listed.operation is EnumGithubGatewayOperation.WORKFLOW_RUNS
    assert (listed.repo, listed.workflow, listed.branch) == (REPO, WORKFLOW, "dev")
    assert (listed.status, listed.limit) == ("failure", 2)
    assert jobs.operation is EnumGithubGatewayOperation.RUN_JOBS
    assert reader.read(REPO, SCHEDULED_JOB, cache_only=True).text == RED_LOG.decode()

    # the transport holds one exchange: a second download would fail the pass
    again = handler.fill(ModelJobLogFillRequest())
    assert (again.filled, again.already_cached, again.failed) == (0, 1, 0)


def test_scheduled_run_filled_inside_the_read_cap(tmp_path: Path) -> None:
    gateway = Gateway(_job(SCHEDULED_JOB, "failure"), _job(SECOND_JOB, "timed_out"))
    handler = _handler(_reader(tmp_path, SCHEDULED_JOB), gateway, max_reads_per_pass=1)

    result = handler.fill(ModelJobLogFillRequest())

    assert (result.considered, result.filled, result.deferred) == (2, 1, 1)


def test_scheduled_run_filled_after_red_pull_request_jobs(tmp_path: Path) -> None:
    gateway = Gateway(_job(SCHEDULED_JOB, "failure"))
    handler = _handler(
        _reader(tmp_path, RED_JOB, SCHEDULED_JOB, SUMMARY_JOB),
        gateway,
        state=watcher_state(),
    )

    result = handler.fill(ModelJobLogFillRequest())

    assert result.filled == 3
    assert [i.run.job_id for i in result.items] == [
        RED_JOB,
        SCHEDULED_JOB,
        SUMMARY_JOB,
    ]


def test_scheduled_run_filled_never_for_a_pull_request_event(tmp_path: Path) -> None:
    gateway = Gateway(_job(SCHEDULED_JOB, "failure"), event="pull_request")

    result = _handler(_reader(tmp_path), gateway).fill(ModelJobLogFillRequest())

    assert result.considered == 0
    assert len(gateway.requests) == 1


def test_scheduled_run_filled_only_for_named_workflows(tmp_path: Path) -> None:
    gateway = Gateway(_job(SCHEDULED_JOB, "failure"))
    handler = _handler(_reader(tmp_path), gateway, scheduled_workflows=())

    result = handler.fill(ModelJobLogFillRequest())
    narrowed = _handler(_reader(tmp_path), gateway).fill(
        ModelJobLogFillRequest(repos=("OmniNode-ai/elsewhere",))
    )

    assert (result.considered, narrowed.considered) == (0, 0)
    assert gateway.requests == []


def test_scheduled_run_filled_listing_failure_is_reported(tmp_path: Path) -> None:
    gateway = Gateway(error="gateway workflow_runs: boom")
    handler = _handler(
        _reader(tmp_path, RED_JOB, SUMMARY_JOB), gateway, state=watcher_state()
    )

    result = handler.fill(ModelJobLogFillRequest())

    assert result.status is EnumJobLogFillStatus.PARTIAL
    assert result.filled == 2
    assert len(result.scheduled_errors) == 1
    assert "boom" in result.scheduled_errors[0]
    assert all(i.outcome is EnumJobLogFillOutcome.FILLED for i in result.items)


def test_scheduled_run_filled_lists_over_the_profile_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, float]] = []
    answer = ModelWorkflowRunsResult(repo=REPO, truncated=False, runs=[])

    def fake_read_over_bus(
        request: ModelGithubGatewayRequest, *, timeout_s: float, lane: str
    ) -> ModelWorkflowRunsResult:
        seen.append((lane, timeout_s))
        return answer

    monkeypatch.setattr(adapter_job_log_readers, "read_over_bus", fake_read_over_bus)
    read = adapter_job_log_readers.build_gateway_reader(
        lane="example-lane", timeout_seconds=3.0
    )
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.WORKFLOW_RUNS,
        repo=REPO,
        workflow=WORKFLOW,
    )

    assert read(request) is answer
    assert seen == [("example-lane", 3.0)]
