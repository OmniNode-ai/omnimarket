# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The idle-runner-waiting-job condition: runners of one label stand idle while jobs of another wait (OMN-28201).

The other runner conditions read whether runners are online, reachable or overloaded; none compares idle runners with
waiting jobs. For each of the overlay's labels this reads the idle and busy runners and the queued jobs that ask for it.
A label whose oldest queued job has waited longer than the overlay's bound breaches once for every other label that has
an idle runner not carrying the waiting label. An unread runner list or job read is INDETERMINATE and dominates: a
partial read cannot say that nothing waits. So is a cut job read that found no breach while a runner is idle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.models.model_repo_write_io import ModelRepoWriteRunner
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_idle_runner import (
    EnumIdleRunnerOutcome,
    ModelIdleRunnerCommand,
    ModelIdleRunnerResult,
    ModelQueuedJob,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelIdleRunnerSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolQueuedJobReader,
    ProtocolRunnerReader,
    QueuedJobsUnreadableError,
    RunnersUnreadableError,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "idle_runner_waiting_job"


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _idle(runner: ModelRepoWriteRunner) -> bool:
    return runner.status == "online" and not runner.busy


def judge(
    *,
    settings: ModelIdleRunnerSettings,
    runners: tuple[ModelRepoWriteRunner, ...],
    jobs: tuple[tuple[str, ModelQueuedJob], ...],
    now: datetime,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """``(alarm lines, per-label readings, breaching subjects)`` for one snapshot; pure.

    ``jobs`` pairs each queued job with its repository.
    """
    waiting = {
        label: [(repo, job) for repo, job in jobs if label in job.labels]
        for label in settings.labels
    }
    oldest = {
        label: max((now - job.created_at).total_seconds() for _, job in found)
        for label, found in waiting.items()
        if found
    }
    readings: list[str] = []
    for label in settings.labels:
        carrying = [r for r in runners if label in r.labels]
        wait = f"{oldest[label]:.0f}s" if label in oldest else "none"
        readings.append(
            f"{label}: idle={sum(map(_idle, carrying))} "
            f"busy={sum(r.busy for r in carrying)} "
            f"waiting={len(waiting[label])} oldest_wait={wait}"
        )
    alarms: list[str] = []
    subjects: list[str] = []
    for label in settings.labels:
        if oldest.get(label, 0.0) <= settings.wait_bound_seconds:
            continue
        for other in settings.labels:
            idle = sum(
                _idle(r) and other in r.labels and label not in r.labels
                for r in runners
            )
            if other == label or not idle:
                continue
            subject = f"{label} waiting, {other} idle"
            repos = sorted({repo for repo, _ in waiting[label]})
            subjects.append(subject)
            alarms.append(
                f"{subject}: {idle} idle {other} runner(s) while "
                f"{len(waiting[label])} waiting job(s) ask for {label}, oldest wait "
                f"{oldest[label]:.0f}s (bound {settings.wait_bound_seconds:g}s) "
                f"in {', '.join(repos)}"
            )
    return tuple(alarms), tuple(readings), tuple(subjects)


class HandlerIdleRunnerWaitingJob:
    """Read the runner list once and each repository's queued jobs once, then judge."""

    def __init__(
        self,
        *,
        settings: ModelIdleRunnerSettings,
        runners: ProtocolRunnerReader,
        jobs: ProtocolQueuedJobReader,
        clock: Callable[[], datetime],
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._runners = runners
        self._jobs = jobs
        self._clock = clock
        self._delivery = delivery

    def handle(self, request: ModelIdleRunnerCommand) -> ModelIdleRunnerResult:
        unread: list[str] = []
        causes: list[str] = []
        runners: tuple[ModelRepoWriteRunner, ...] = ()
        try:
            runners = self._runners.read(self._settings.repositories[0])
        except RunnersUnreadableError as exc:
            unread.append("unreadable:runners")
            causes.append(f"runner list ({exc})")
        else:
            if not any(r.labels for r in runners):
                unread.append("unreadable:runners")
                causes.append(
                    "runner list (no runner carries a label: the list is empty or "
                    "the node that served it is older than this reader)"
                )
        jobs: list[tuple[str, ModelQueuedJob]] = []
        cut: list[str] = []
        for repository in self._settings.repositories:
            try:
                reading = self._jobs.read(repository)
            except QueuedJobsUnreadableError as exc:
                unread.append(f"unreadable:{repository}")
                causes.append(f"{repository} ({exc})")
                continue
            jobs.extend((repository, job) for job in reading.jobs)
            if reading.truncated:
                cut.append(repository)
        if unread:
            return self._finish(
                request,
                EnumIdleRunnerOutcome.INDETERMINATE,
                (),
                (),
                tuple(unread),
                f"UNREADABLE: {'; '.join(causes)}",
            )
        alarms, readings, subjects = judge(
            settings=self._settings,
            runners=runners,
            jobs=tuple(jobs),
            now=self._clock(),
        )
        evidence = "; ".join(readings)
        if cut:
            evidence += f"; job read cut in {', '.join(cut)}, counts are a floor"
        if alarms:
            return self._finish(
                request,
                EnumIdleRunnerOutcome.ALARM,
                alarms,
                readings,
                subjects,
                evidence,
            )
        if cut and any(
            _idle(r) and set(r.labels) & set(self._settings.labels) for r in runners
        ):
            return self._finish(
                request,
                EnumIdleRunnerOutcome.INDETERMINATE,
                (),
                readings,
                tuple(f"cut:{repository}" for repository in cut),
                evidence,
            )
        return self._finish(
            request, EnumIdleRunnerOutcome.OK, (), readings, (), evidence
        )

    def _finish(
        self,
        request: ModelIdleRunnerCommand,
        outcome: EnumIdleRunnerOutcome,
        alarms: tuple[str, ...],
        readings: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelIdleRunnerResult:
        failure = ""
        if outcome is EnumIdleRunnerOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumIdleRunnerOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelIdleRunnerResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=alarms,
            readings=readings,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self, request: ModelIdleRunnerCommand, result: ModelIdleRunnerResult
    ) -> ModelIdleRunnerResult:
        """Hand the verdict to the alarm delivery; a probe never delivers, an OK clears an open episode."""
        if self._delivery is None or not request.write:
            return result
        entries: tuple[str, ...] = ()
        try:
            typed = []
            for line in result.alarms:
                subject, _, detail = line.partition(": ")
                typed.append(
                    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)
                )
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(typed),
                    evidence=result.evidence,
                )
            )
        except (ValueError, OSError) as exc:
            failure = f"delivery-unavailable:{type(exc).__name__}"
        else:
            entries = tuple(
                f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
                for d in reply.deliveries
            )
            if reply.outcome is not EnumDeliveryOutcome.FAILED:
                return result.model_copy(update={"delivery": entries})
            failure = f"delivery-failed:{reply.failure}"
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelIdleRunnerResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "idle_runner_waiting_job_run_completed"
        if result.outcome is EnumIdleRunnerOutcome.OK
        else "idle_runner_waiting_job_run_failed"
    ]
    return [
        (topics["idle_runner_waiting_job_run_started"], {"correlation_id": cid}),
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        ),
    ]


__all__ = [
    "CONDITION",
    "HandlerIdleRunnerWaitingJob",
    "events_for",
    "judge",
    "load_topics",
]
