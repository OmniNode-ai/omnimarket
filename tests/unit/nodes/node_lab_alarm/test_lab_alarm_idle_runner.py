# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab alarm's idle-runner-waiting-job condition (OMN-28201).

The reading of 2026-12-23T00:55Z, with names replaced: all 44 general runners busy, all 15 merge queue runners idle, and
two merge group jobs of the general label waiting more than twenty minutes. Nothing alarmed. Clear: every runner busy, or
the wait under the overlay's bound. INDETERMINATE: a runner list or a job read that failed.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from omnimarket.delegated_test_loop import lane_bus
from omnimarket.handlers.scm import handler_scm_dispatch
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelRunJob,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.models.model_repo_write_io import ModelRepoWriteRunner
from omnimarket.models.scm import EnumScmNode
from omnimarket.nodes.node_lab_alarm.adapters.runner_adapters import (
    BusFleetReader,
    GatewayQueuedJobReader,
    InMemoryFleetReader,
    InMemoryQueuedJobReader,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_idle_runner_waiting_job import (
    HandlerIdleRunnerWaitingJob,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_idle_runner import (
    EnumIdleRunnerOutcome,
    ModelIdleRunnerCommand,
    ModelIdleRunnerResult,
    ModelQueuedJob,
    ModelQueuedJobsReading,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelIdleRunnerSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    QueuedJobsUnreadableError,
    RunnersUnreadableError,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    run_idle_runner_waiting_job,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 23, 0, 55, tzinfo=UTC)
_GENERAL = "example-general-pool"
_QUEUE = "example-merge-queue-pool"
_REPOS = ("example-org/infra", "example-org/plugins", "example-org/internal")


def _settings(**changes: object) -> ModelIdleRunnerSettings:
    values: dict[str, object] = {
        "repositories": _REPOS,
        "labels": (_GENERAL, _QUEUE),
        "wait_bound_seconds": 300,
        "runs_limit": 100,
        "max_job_reads": 20,
        "timeout_seconds": 30,
    }
    values.update(changes)
    return ModelIdleRunnerSettings.model_validate(values)


def _runners(
    *, general_busy: int = 44, queue_busy: int = 0
) -> list[ModelRepoWriteRunner]:
    pools = ((_GENERAL, 44, general_busy), (_QUEUE, 15, queue_busy))
    return [
        ModelRepoWriteRunner(
            id=base * 100 + index + 1,
            name=f"runner-{base}-{index}",
            status="online",
            busy=index < busy,
            labels=("self-hosted", label),
        )
        for base, (label, total, busy) in enumerate(pools)
        for index in range(total)
    ]


def _job(job_id: int, waited: timedelta, label: str = _GENERAL) -> ModelQueuedJob:
    return ModelQueuedJob(
        run_id=job_id * 10,
        job_id=job_id,
        name="merge group gate",
        labels=("self-hosted", label),
        created_at=_NOW - waited,
    )


def _jobs(*jobs: ModelQueuedJob) -> InMemoryQueuedJobReader:
    return InMemoryQueuedJobReader(
        {_REPOS[0]: ModelQueuedJobsReading(jobs=jobs, truncated=False)},
        default=ModelQueuedJobsReading(jobs=(), truncated=False),
    )


def _run(
    runners: InMemoryFleetReader,
    jobs: InMemoryQueuedJobReader,
    settings: ModelIdleRunnerSettings | None = None,
) -> ModelIdleRunnerResult:
    handler = HandlerIdleRunnerWaitingJob(
        settings=settings or _settings(),
        runners=runners,
        jobs=jobs,
        clock=lambda: _NOW,
        delivery=None,
    )
    return handler.handle(ModelIdleRunnerCommand(correlation_id="t-1", write=False))


_RECORDED_JOBS = (
    _job(1, timedelta(minutes=22)),
    _job(2, timedelta(minutes=21)),
)


def test_idle_runner_waiting_job_alarms_on_the_recorded_reading() -> None:
    result = _run(InMemoryFleetReader(_runners()), _jobs(*_RECORDED_JOBS))
    assert result.outcome is EnumIdleRunnerOutcome.ALARM
    assert len(result.alarms) == 1
    alarm = result.alarms[0]
    assert alarm.startswith(f"{_GENERAL} waiting, {_QUEUE} idle: ")
    assert "15 idle" in alarm
    assert "2 waiting job(s)" in alarm
    assert "1320s" in alarm
    assert f"{_QUEUE}: idle=15 busy=0 waiting=0 oldest_wait=none" in result.readings
    assert f"{_GENERAL}: idle=0 busy=44 waiting=2 oldest_wait=1320s" in result.readings


def test_idle_runner_clear_or_unknown_every_runner_busy() -> None:
    result = _run(InMemoryFleetReader(_runners(queue_busy=15)), _jobs(*_RECORDED_JOBS))
    assert result.outcome is EnumIdleRunnerOutcome.OK
    assert result.alarms == ()


@pytest.mark.parametrize("waited", [timedelta(seconds=299), timedelta(seconds=300)])
def test_idle_runner_clear_or_unknown_wait_under_the_bound(waited: timedelta) -> None:
    result = _run(InMemoryFleetReader(_runners()), _jobs(_job(1, waited)))
    assert result.outcome is EnumIdleRunnerOutcome.OK


def test_idle_runner_clear_or_unknown_idle_runner_of_the_same_label_only() -> None:
    result = _run(
        InMemoryFleetReader(_runners(general_busy=43, queue_busy=15)),
        _jobs(*_RECORDED_JOBS),
    )
    assert result.outcome is EnumIdleRunnerOutcome.OK


def test_idle_runner_clear_or_unknown_offline_runner_is_not_idle() -> None:
    runners = [
        r.model_copy(update={"status": "offline"}) if _QUEUE in r.labels else r
        for r in _runners()
    ]
    result = _run(InMemoryFleetReader(runners), _jobs(*_RECORDED_JOBS))
    assert result.outcome is EnumIdleRunnerOutcome.OK


def test_idle_runner_clear_or_unknown_runner_list_failed() -> None:
    result = _run(InMemoryFleetReader(unreadable="no terminal"), _jobs(*_RECORDED_JOBS))
    assert result.outcome is EnumIdleRunnerOutcome.INDETERMINATE
    assert result.alarms == ()
    assert "no terminal" in result.evidence


def test_idle_runner_clear_or_unknown_runner_list_without_labels() -> None:
    unlabelled = [r.model_copy(update={"labels": ()}) for r in _runners()]
    result = _run(InMemoryFleetReader(unlabelled), _jobs(*_RECORDED_JOBS))
    assert result.outcome is EnumIdleRunnerOutcome.INDETERMINATE


def test_idle_runner_clear_or_unknown_job_read_failed() -> None:
    jobs = InMemoryQueuedJobReader(
        {_REPOS[0]: ModelQueuedJobsReading(jobs=_RECORDED_JOBS, truncated=False)},
        default=ModelQueuedJobsReading(jobs=(), truncated=False),
        unreadable={_REPOS[2]: "HTTP 403"},
    )
    result = _run(InMemoryFleetReader(_runners()), jobs)
    assert result.outcome is EnumIdleRunnerOutcome.INDETERMINATE
    assert result.alarms == ()


def test_idle_runner_clear_or_unknown_cut_read_with_idle_runners_is_not_ok() -> None:
    jobs = InMemoryQueuedJobReader(
        default=ModelQueuedJobsReading(jobs=(), truncated=True)
    )
    result = _run(InMemoryFleetReader(_runners()), jobs)
    assert result.outcome is EnumIdleRunnerOutcome.INDETERMINATE


def test_idle_runner_repositories_from_overlay_reads_each_declared_repository() -> None:
    jobs = _jobs()
    runners = InMemoryFleetReader(_runners())
    _run(runners, jobs)
    assert tuple(jobs.calls) == _REPOS
    assert runners.calls == [_REPOS[0]]


def test_idle_runner_repositories_from_overlay_bound_and_labels() -> None:
    assert (
        _run(
            InMemoryFleetReader(_runners()),
            _jobs(*_RECORDED_JOBS),
            _settings(wait_bound_seconds=3600),
        ).outcome
        is EnumIdleRunnerOutcome.OK
    )
    package = (
        Path(__file__).resolve().parents[4] / "src/omnimarket/nodes/node_lab_alarm"
    )
    for name in (
        "handlers/handler_idle_runner_waiting_job.py",
        "adapters/runner_adapters.py",
    ):
        source = (package / name).read_text(encoding="utf-8")
        for forbidden in (*_REPOS, _GENERAL, _QUEUE, "omninode", "300"):
            assert forbidden not in source.split('"""', 2)[2]
    with pytest.raises(ValueError, match="labels"):
        ModelIdleRunnerSettings.model_validate({"repositories": _REPOS})


class _FakeGateway:
    """Answers one queued job in one old run; records each request."""

    def __init__(self, job: dict[str, object]) -> None:
        self.job = job
        self.requests: list[ModelGithubGatewayRequest] = []

    def read(self, request: ModelGithubGatewayRequest) -> object:
        self.requests.append(request)
        if request.operation is EnumGithubGatewayOperation.WORKFLOW_RUNS:
            runs = (
                [
                    ModelWorkflowRunSummary(
                        id=7,
                        name="gate",
                        workflow_id=1,
                        head_sha="a" * 40,
                        event="merge_group",
                        status="in_progress",
                        run_number=1,
                        run_attempt=1,
                        created_at="2026-12-23T00:30:00Z",
                        updated_at="2026-12-23T00:30:00Z",
                        html_url="https://example.invalid/7",
                    )
                ]
                if request.status == "in_progress"
                else []
            )
            return ModelWorkflowRunsResult(
                repo=request.repo, truncated=False, runs=runs
            )
        return ModelRunJobsResult(
            repo=request.repo,
            run_id=7,
            truncated=False,
            jobs=[ModelRunJob.model_validate(self.job)],
        )


_QUEUED_JOB: dict[str, object] = {
    "id": 70,
    "name": "gate",
    "status": "queued",
    "run_attempt": 1,
    "labels": ["self-hosted", _GENERAL],
    "created_at": "2026-12-23T00:33:00Z",
}


def test_idle_runner_waiting_job_gateway_reader_reads_each_run_once() -> None:
    gateway = _FakeGateway(_QUEUED_JOB)
    reading = GatewayQueuedJobReader(_settings(), lambda: _NOW, client=gateway).read(
        _REPOS[0]
    )
    assert [r.status for r in gateway.requests] == ["queued", "in_progress", None]
    assert [j.job_id for j in reading.jobs] == [70]
    assert reading.truncated is False


def test_idle_runner_clear_or_unknown_gateway_without_labels_is_unreadable() -> None:
    older = {k: v for k, v in _QUEUED_JOB.items() if k not in ("labels", "created_at")}
    reader = GatewayQueuedJobReader(
        _settings(), lambda: _NOW, client=_FakeGateway(older)
    )
    with pytest.raises(QueuedJobsUnreadableError, match="older"):
        reader.read(_REPOS[0])


def test_idle_runner_clear_or_unknown_write_node_refusal_is_unreadable() -> None:
    def refuse(*_: object) -> dict[str, str]:
        return {"outcome": "failed", "failure_reason": "runner_not_allowed"}

    reader = BusFleetReader(_settings(), "a-lane", send=refuse)
    with pytest.raises(RunnersUnreadableError, match="runner_not_allowed"):
        reader.read(_REPOS[0])


def test_idle_runner_clear_or_unknown_default_send_asks_the_write_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[object] = []
    lanes: list[str] = []

    @contextlib.asynccontextmanager
    async def opener(
        bus: str, lane: str, kafka_bootstrap: str | None, root: Path | None
    ) -> AsyncIterator[object]:
        lanes.append(lane)
        yield object()

    class Caller:
        def __init__(self, bus: object) -> None:
            pass

        async def call_topics(self, **kwargs: object) -> SimpleNamespace:
            asked.append(kwargs["topics"])
            return SimpleNamespace(
                failed=True, payload={"status": "failed", "failure_reason": "refused"}
            )

    monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
    monkeypatch.setattr(handler_scm_dispatch, "ScmBusCaller", Caller)
    with pytest.raises(RunnersUnreadableError, match="got no answer"):
        BusFleetReader(_settings(), "a-lane").read(_REPOS[0])
    assert lanes == ["a-lane"]
    assert asked == [handler_scm_dispatch.load_topics(EnumScmNode.WRITE)]


def test_idle_runner_waiting_job_scheduled_run_records_each_label(
    tmp_path: Path,
) -> None:
    record = tmp_path / "verdicts.jsonl"
    raw = yaml.safe_load(
        (
            Path(__file__).resolve().parents[4]
            / "src/omnimarket/nodes/node_lab_alarm/overlay.example.yaml"
        ).read_text(encoding="utf-8")
    )
    raw["bus"] = {**raw["bus"], "backend": "runtime"}
    raw["verdict_record"] = {"path": str(record)}
    raw.pop("alarm_delivery", None)
    handler = HandlerIdleRunnerWaitingJob(
        settings=_settings(),
        runners=InMemoryFleetReader(_runners()),
        jobs=_jobs(*_RECORDED_JOBS),
        clock=lambda: _NOW,
        delivery=None,
    )
    lines: list[str] = []
    code = run_idle_runner_waiting_job(
        "idle-runner-waiting-job",
        overlay=ModelLabAlarmOverlay.model_validate(raw),
        handler=handler,
        out=lines.append,
    )
    assert code == 2
    evidence = json.loads(record.read_text())["reports"][0]["evidence"]
    assert f"{_QUEUE}: idle=15" in evidence
    assert "oldest_wait=1320s" in evidence
