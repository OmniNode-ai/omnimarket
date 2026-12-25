# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The failed-jobs condition: a Job of a lab Kubernetes namespace ended Failed inside the window (OMN-28033).

The container-restarts condition reads docker containers only, so a CronJob whose Job turns red (the lab projection
writer restart alarm, the lab database reconcile) reached nobody. For each namespace the overlay lists, every Job whose
``Failed`` condition is true and whose failure time is inside ``window_seconds`` breaches under the subject
``<namespace>/<owner>``, the owner being the CronJob that made the Job (the Job itself when it has none), so a CronJob
that fails every five minutes is one episode, not one per Job. A Job that completed, or is still running, does not
breach. A namespace that cannot be read, or an answer that is not a Job list, is INDETERMINATE and dominates: a partial
read that found nothing wrong says nothing about the namespace it could not reach.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_failed_jobs import (
    EnumFailedJobsOutcome,
    ModelFailedJobsCommand,
    ModelFailedJobsResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelFailedJobsSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    JobsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolJobReader,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "failed_jobs"

_DETAIL_LIMIT = 200


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _parse_time(text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class _Failure:
    """One Job that ended Failed: who owns it, when it failed and why."""

    def __init__(
        self, owner: str, job: str, failed_at: datetime, reason: str, message: str
    ) -> None:
        self.owner = owner
        self.job = job
        self.failed_at = failed_at
        self.reason = reason
        self.message = message


def _failures(document: str, namespace: str) -> tuple[int, list[_Failure]]:
    """The Job count of a ``kubectl get jobs -o json`` answer and every Job in it that ended Failed."""
    try:
        data = json.loads(document)
    except ValueError:
        raise JobsUnreadableError(f"{namespace}: the answer is not JSON") from None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise JobsUnreadableError(f"{namespace}: the answer is not a Job list")
    failures: list[_Failure] = []
    for item in items:
        if not isinstance(item, dict):
            raise JobsUnreadableError(f"{namespace}: a Job entry is not an object")
        meta = item.get("metadata") or {}
        name = str(meta.get("name") or "")
        if not name:
            raise JobsUnreadableError(f"{namespace}: a Job entry names no Job")
        for condition in (item.get("status") or {}).get("conditions") or []:
            if condition.get("type") != "Failed" or condition.get("status") != "True":
                continue
            failed_at = _parse_time(str(condition.get("lastTransitionTime") or ""))
            if failed_at is None:
                raise JobsUnreadableError(
                    f"{namespace}/{name}: the Failed condition carries no readable time"
                )
            owner = next(
                (
                    str(ref.get("name"))
                    for ref in meta.get("ownerReferences") or []
                    if ref.get("kind") == "CronJob" and ref.get("name")
                ),
                name,
            )
            failures.append(
                _Failure(
                    owner,
                    name,
                    failed_at,
                    str(condition.get("reason") or "unknown"),
                    str(condition.get("message") or ""),
                )
            )
            break
    return len(items), failures


def _missing_success(
    document: str, subject: str, max_age_seconds: float, now: datetime
) -> tuple[str, str]:
    """What the run reads of one required CronJob, and why it alarms (empty when its success is recent enough)."""
    if not document:
        return f"{subject}: absent", "the CronJob does not exist"
    try:
        data = json.loads(document)
        meta = data["metadata"]
        status = data.get("status") or {}
        last = status.get("lastSuccessfulTime")
        since = _parse_time(str(last or meta.get("creationTimestamp") or ""))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise JobsUnreadableError(f"{subject}: the answer is not a CronJob") from None
    if since is None:
        raise JobsUnreadableError(f"{subject}: the CronJob carries no readable time")
    said = f"last succeeded at {last}" if last else "has never succeeded"
    reading = f"{subject}: {said}"
    if (now - since).total_seconds() <= max_age_seconds:
        return reading, ""
    return reading, f"{said}; a success at least every {max_age_seconds:g}s is required"


class HandlerFailedJobs:
    """Read every watched namespace's Jobs; a Failed Job inside the window alarms, an unreadable namespace dominates."""

    def __init__(
        self,
        *,
        settings: ModelFailedJobsSettings,
        reader: ProtocolJobReader,
        clock: Callable[[], datetime],
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._clock = clock
        self._delivery = delivery

    def handle(self, request: ModelFailedJobsCommand) -> ModelFailedJobsResult:
        now = self._clock()
        readings: list[str] = []
        unreadable: list[str] = []
        breaches: dict[str, _Failure] = {}
        counts: dict[str, int] = {}
        for namespace in self._settings.namespaces:
            try:
                total, failures = _failures(
                    self._reader.read(namespace, self._settings.timeout_seconds),
                    namespace,
                )
            except JobsUnreadableError as exc:
                unreadable.append(f"{namespace} ({exc})")
                continue
            recent = [
                f
                for f in failures
                if (now - f.failed_at).total_seconds() <= self._settings.window_seconds
            ]
            readings.append(
                f"{namespace}: {total} jobs, {len(recent)} failed in window"
            )
            for failure in recent:
                subject = f"{namespace}/{failure.owner}"
                counts[subject] = counts.get(subject, 0) + 1
                newest = breaches.get(subject)
                if newest is None or failure.failed_at > newest.failed_at:
                    breaches[subject] = failure
        missing: dict[str, str] = {}
        for required in self._settings.required_successes:
            subject = f"{required.namespace}/{required.cronjob}"
            try:
                reading, why = _missing_success(
                    self._reader.read_cronjob(
                        required.namespace,
                        required.cronjob,
                        self._settings.timeout_seconds,
                    ),
                    subject,
                    required.max_age_seconds,
                    now,
                )
            except JobsUnreadableError as exc:
                unreadable.append(f"{subject} ({exc})")
                continue
            readings.append(reading)
            if why:
                missing[subject] = why
        evidence = f"jobs read: {'; '.join(readings) or 'none'}"
        if unreadable:
            return self._finish(
                request,
                EnumFailedJobsOutcome.INDETERMINATE,
                (),
                tuple(readings),
                tuple(f"unreadable:{line.partition(' (')[0]}" for line in unreadable),
                f"{evidence}; UNREADABLE: {'; '.join(unreadable)}",
            )
        if breaches or missing:
            # One alarm per CronJob: a failed Job says more than the missing success it causes.
            lines = {
                subject: f"{subject}: {why[:_DETAIL_LIMIT]}"
                for subject, why in missing.items()
            }
            lines |= {
                subject: self._alarm_line(subject, failure, counts[subject])
                for subject, failure in breaches.items()
            }
            return self._finish(
                request,
                EnumFailedJobsOutcome.ALARM,
                tuple(lines[subject] for subject in sorted(lines)),
                tuple(readings),
                tuple(sorted(lines)),
                evidence,
            )
        return self._finish(
            request,
            EnumFailedJobsOutcome.OK,
            (),
            tuple(readings),
            (),
            f"{evidence}; no Job failed inside the {self._settings.window_seconds:g}s window",
        )

    @staticmethod
    def _alarm_line(subject: str, failure: _Failure, count: int) -> str:
        detail = (
            f"Job {failure.job} failed at {failure.failed_at:%Y-%m-%dT%H:%M:%SZ} "
            f"({failure.reason}: {failure.message or 'no message'}); "
            f"{count} failed Job(s) of {failure.owner} inside the window"
        )
        return f"{subject}: {detail[:_DETAIL_LIMIT]}"

    def _finish(
        self,
        request: ModelFailedJobsCommand,
        outcome: EnumFailedJobsOutcome,
        alarms: tuple[str, ...],
        readings: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelFailedJobsResult:
        failure = ""
        if outcome is EnumFailedJobsOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumFailedJobsOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelFailedJobsResult(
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
        self, request: ModelFailedJobsCommand, result: ModelFailedJobsResult
    ) -> ModelFailedJobsResult:
        """Hand the verdict to the alarm delivery; a probe never delivers.

        An OK is handed over too: it is what clears an episode an alarm opened. A delivery that fails or cannot run is
        named in the result's failure, so the run ends as an alarm meanwhile.
        """
        if self._delivery is None or not request.write:
            return result
        try:
            typed = []
            for line in result.alarms:
                subject, separator, detail = line.partition(": ")
                if not separator:
                    raise ValueError(
                        f"alarm line {line!r} names no subject before ': '"
                    )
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
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(
            f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
            for d in reply.deliveries
        )
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelFailedJobsResult, entries: tuple[str, ...], failure: str
    ) -> ModelFailedJobsResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelFailedJobsResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    chain: list[tuple[str, dict[str, object]]] = [
        (topics["failed_jobs_run_started"], {"correlation_id": cid})
    ]
    final = topics[
        "failed_jobs_run_completed"
        if result.outcome is EnumFailedJobsOutcome.OK
        else "failed_jobs_run_failed"
    ]
    chain.append(
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        )
    )
    return chain


__all__ = [
    "CONDITION",
    "HandlerFailedJobs",
    "events_for",
    "load_topics",
]
