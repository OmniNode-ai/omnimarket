# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runner and queued-job readers of the idle-runner-waiting-job condition (OMN-28201).

The runner list is the write node's ``runner_list`` operation, asked over the bus. The jobs are the gateway node's
``workflow_runs`` and ``run_jobs`` operations. In-memory doubles stand in for both.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from functools import partial

from pydantic import JsonValue, ValidationError

from omnimarket.handlers.scm.handler_gateway_read_client import (
    _token_resolves,
    read_in_process,
    read_over_bus,
)
from omnimarket.handlers.scm.handler_scm_dispatch import load_topics
from omnimarket.models.model_gateway_node_skew import GatewayReadError, failure_error
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.models.model_repo_write_io import (
    EnumRepoWriteOperation,
    ModelRepoWriteCompleted,
    ModelRepoWriteRequest,
    ModelRepoWriteRunner,
)
from omnimarket.models.scm import EnumScmNode
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import (
    BusQueryCaller,
    ProtocolGatewayReader,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_idle_runner import (
    ModelQueuedJob,
    ModelQueuedJobsReading,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelIdleRunnerSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    QueuedJobsUnreadableError,
    RunnersUnreadableError,
)

__all__ = [
    "BusFleetReader",
    "GatewayQueuedJobReader",
    "InMemoryFleetReader",
    "InMemoryQueuedJobReader",
]

#: A queued job sits in a run not yet started, or in one already running its other jobs.
_RUN_STATUSES = ("queued", "in_progress")


class InMemoryFleetReader:
    """Serves the fixture runners, or refuses with ``unreadable``."""

    def __init__(
        self,
        runners: Sequence[ModelRepoWriteRunner] = (),
        unreadable: str | None = None,
    ) -> None:
        self.runners = tuple(runners)
        self.unreadable = unreadable
        self.calls: list[str] = []

    def read(self, repository: str) -> tuple[ModelRepoWriteRunner, ...]:
        self.calls.append(repository)
        if self.unreadable is not None:
            raise RunnersUnreadableError(self.unreadable)
        return self.runners


class InMemoryQueuedJobReader:
    """Serves the fixture reading of each repository, ``default`` for any other."""

    def __init__(
        self,
        readings: Mapping[str, ModelQueuedJobsReading] | None = None,
        default: ModelQueuedJobsReading | None = None,
        unreadable: Mapping[str, str] | None = None,
    ) -> None:
        self.readings = dict(readings or {})
        self.default = default
        self.unreadable = dict(unreadable or {})
        self.calls: list[str] = []

    def read(self, repository: str) -> ModelQueuedJobsReading:
        self.calls.append(repository)
        if repository in self.unreadable:
            raise QueuedJobsUnreadableError(self.unreadable[repository])
        reading = self.readings.get(repository, self.default)
        if reading is None:
            raise QueuedJobsUnreadableError(f"{repository} is not a fixture repository")
        return reading


def _write_node_over_bus(
    lane: str, request: ModelRepoWriteRequest, timeout_s: float
) -> dict[str, JsonValue]:
    """Publish one write-node command on the overlay's lane and return its terminal payload."""
    caller = BusQueryCaller(
        lane, timeout_s, topics=lambda: load_topics(EnumScmNode.WRITE)
    )
    terminal = caller.ask(request, request.correlation_id)
    if terminal.failed or terminal.payload.get("status") == "failed":
        raise failure_error(request.operation.value, terminal.payload)
    return terminal.payload


class BusFleetReader:
    """``runner_list`` on the deployed write node."""

    def __init__(
        self,
        settings: ModelIdleRunnerSettings,
        lane: str,
        send: Callable[[ModelRepoWriteRequest, float], dict[str, JsonValue]]
        | None = None,
    ) -> None:
        self._settings = settings
        self._send = send or partial(_write_node_over_bus, lane)

    def read(self, repository: str) -> tuple[ModelRepoWriteRunner, ...]:
        correlation_id = uuid.uuid4()
        request = ModelRepoWriteRequest(
            correlation_id=correlation_id,
            operation=EnumRepoWriteOperation.RUNNER_LIST,
            repo=repository,
            idempotency_key=f"lab-alarm-runner-list-{correlation_id.hex}",
            requested_by_lane="lab-alarm",
        )
        try:
            payload = self._send(request, self._settings.timeout_seconds)
        except RunnersUnreadableError:
            raise
        except Exception as exc:
            raise RunnersUnreadableError(
                f"runner_list got no answer: {type(exc).__name__}"
            ) from None
        body = payload.get("result", payload)
        if not isinstance(body, dict):
            raise RunnersUnreadableError("runner_list answered untyped")
        if body.get("outcome") != "completed":
            raise RunnersUnreadableError(
                f"runner_list was not completed: {str(body.get('failure_reason'))[:200]}"
            )
        try:
            completed = ModelRepoWriteCompleted.model_validate(body)
        except ValidationError:
            raise RunnersUnreadableError("runner_list answered untyped") from None
        if completed.runners is None:
            raise RunnersUnreadableError("runner_list answered with no runner list")
        return completed.runners


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class GatewayQueuedJobReader:
    """One listing per run status, then ``run_jobs`` for the oldest runs up to the overlay's cap."""

    def __init__(
        self,
        settings: ModelIdleRunnerSettings,
        clock: Callable[[], datetime],
        client: ProtocolGatewayReader | None = None,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._client = client

    def _route(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        if _token_resolves():
            return read_in_process(request)
        return read_over_bus(request, timeout_s=self._settings.timeout_seconds)

    def _read(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        try:
            if self._client is not None:
                return self._client.read(request)
            return self._route(request)
        except GatewayReadError as exc:
            raise QueuedJobsUnreadableError(str(exc)[:200]) from exc
        except Exception as exc:
            raise QueuedJobsUnreadableError(
                f"the gateway read failed: {type(exc).__name__}"
            ) from exc

    def read(self, repository: str) -> ModelQueuedJobsReading:
        runs: dict[int, ModelWorkflowRunSummary] = {}
        cut = False
        for status in _RUN_STATUSES:
            listed = self._read(
                ModelGithubGatewayRequest(
                    operation=EnumGithubGatewayOperation.WORKFLOW_RUNS,
                    repo=repository,
                    status=status,
                    limit=self._settings.runs_limit,
                )
            )
            if not isinstance(listed, ModelWorkflowRunsResult):
                raise QueuedJobsUnreadableError("the gateway answered no workflow runs")
            # The listing is newest first, so a cut one dropped the oldest runs.
            cut = cut or listed.truncated
            runs.update({run.id: run for run in listed.runs})
        oldest_first = sorted(runs.values(), key=lambda run: run.created_at)
        bound = timedelta(seconds=self._settings.wait_bound_seconds)
        now = self._clock()
        unread = oldest_first[self._settings.max_job_reads :]
        cut = cut or any(now - _time(run.created_at) > bound for run in unread)
        jobs: list[ModelQueuedJob] = []
        for run in oldest_first[: self._settings.max_job_reads]:
            result = self._read(
                ModelGithubGatewayRequest(
                    operation=EnumGithubGatewayOperation.RUN_JOBS,
                    repo=repository,
                    run_id=run.id,
                )
            )
            if not isinstance(result, ModelRunJobsResult):
                raise QueuedJobsUnreadableError("the gateway answered no run jobs")
            cut = cut or result.truncated
            for job in result.jobs:
                if job.status != "queued":
                    continue
                if not job.labels or job.created_at is None:
                    raise QueuedJobsUnreadableError(
                        f"job {job.id} carries no labels or creation time: the "
                        "gateway is older than this reader"
                    )
                jobs.append(
                    ModelQueuedJob(
                        run_id=run.id,
                        job_id=job.id,
                        name=job.name,
                        labels=tuple(job.labels),
                        created_at=_time(job.created_at),
                    )
                )
        return ModelQueuedJobsReading(jobs=tuple(jobs), truncated=cut)
