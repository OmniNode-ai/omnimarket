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

A subject of a namespace that was read and does not breach is named as cleared, so its episode ends although other
Jobs still alarm and its next failure posts again. That includes a subject whose Jobs are all gone: the delivery,
which holds the open episodes, ends each one of a namespace that was read and does not alarm, except a required
success whose CronJob could not be read. A namespace that was not read clears nothing.

With a ``backup_coverage`` block (OMN-28167) coverage is judged from the databases too: every running workload of a
declared namespace whose image is one of the contract's database images, and every declared outside database, needs a
coverage entry that names a required backup job or an exemption. One that has none is an ALARM, and so is a namespace
list or a workload list that cannot be read, because a database nobody could see is not covered. These alarms are
raised although a Job read failed in the same run.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any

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


def _failures(document: str, namespace: str) -> tuple[int, set[str], list[_Failure]]:
    """The Job count of a ``kubectl get jobs -o json`` answer, every Job owner and every Job that ended Failed."""
    try:
        data = json.loads(document)
    except ValueError:
        raise JobsUnreadableError(f"{namespace}: the answer is not JSON") from None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise JobsUnreadableError(f"{namespace}: the answer is not a Job list")
    owners: set[str] = set()
    failures: list[_Failure] = []
    for item in items:
        if not isinstance(item, dict):
            raise JobsUnreadableError(f"{namespace}: a Job entry is not an object")
        meta = item.get("metadata") or {}
        name = str(meta.get("name") or "")
        if not name:
            raise JobsUnreadableError(f"{namespace}: a Job entry names no Job")
        owner = next(
            (
                str(ref.get("name"))
                for ref in meta.get("ownerReferences") or []
                if ref.get("kind") == "CronJob" and ref.get("name")
            ),
            name,
        )
        owners.add(owner)
        for condition in (item.get("status") or {}).get("conditions") or []:
            if condition.get("type") != "Failed" or condition.get("status") != "True":
                continue
            failed_at = _parse_time(str(condition.get("lastTransitionTime") or ""))
            if failed_at is None:
                raise JobsUnreadableError(
                    f"{namespace}/{name}: the Failed condition carries no readable time"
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
    return len(items), owners, failures


def load_database_images(path: Traversable = CONTRACT) -> frozenset[str]:
    """The image names that make a workload a database, from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return frozenset(contract["backup_coverage_bounds"]["database_images"])


def _image_name(image: str) -> str:
    """The repository's last segment: registry, path, tag and digest dropped."""
    return image.partition("@")[0].rsplit("/", 1)[-1].partition(":")[0]


def _names(document: str, label: str) -> list[dict[str, Any]]:
    """The items of a kubectl JSON list, each with a name, or raise JobsUnreadableError."""
    try:
        items = json.loads(document)["items"]
        if not all(item["metadata"]["name"] for item in items):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise JobsUnreadableError(f"{label}: the answer is not a list") from None
    return list(items)


def _databases(document: str, namespace: str, images: frozenset[str]) -> dict[str, str]:
    """``<namespace>/<workload>`` to its database image, for every workload that is not scaled to zero."""
    found: dict[str, str] = {}
    for item in _names(document, namespace):
        try:
            spec = item["spec"]
            containers = spec["template"]["spec"]["containers"]
            matched = [
                c["image"] for c in containers if _image_name(c["image"]) in images
            ]
            name = item["metadata"]["name"]
        except (KeyError, TypeError, AttributeError):
            raise JobsUnreadableError(
                f"{namespace}: a workload entry names no containers"
            ) from None
        if matched and spec.get("replicas") != 0:
            found[f"{namespace}/{name}"] = matched[0]
    return found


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
        read: set[str] = set()
        seen: set[str] = set()
        held: set[str] = set()
        for namespace in self._settings.namespaces:
            try:
                total, owners, failures = _failures(
                    self._reader.read(namespace, self._settings.timeout_seconds),
                    namespace,
                )
            except JobsUnreadableError as exc:
                unreadable.append(f"{namespace} ({exc})")
                continue
            read.add(namespace)
            seen.update(f"{namespace}/{owner}" for owner in owners)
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
                # Its missing success may still hold, whatever its Jobs say.
                seen.discard(subject)
                held.add(subject)
                continue
            readings.append(reading)
            if required.namespace in read:
                seen.add(subject)
            if why:
                missing[subject] = why
        cleared = tuple(sorted(seen - set(breaches) - set(missing)))
        scopes = tuple(f"{namespace}/" for namespace in sorted(read))
        judged = (scopes, tuple(sorted(held)))
        uncovered, covered = self._coverage()
        readings.extend(covered)
        evidence = f"jobs read: {'; '.join(readings) or 'none'}"
        unread = tuple(f"unreadable:{line.partition(' (')[0]}" for line in unreadable)
        if unreadable:
            evidence = f"{evidence}; UNREADABLE: {'; '.join(unreadable)}"
        # An uncovered database is reported although a Job read failed: an ALARM clears no other episode.
        if unreadable and not uncovered:
            return self._finish(
                request,
                EnumFailedJobsOutcome.INDETERMINATE,
                (),
                tuple(readings),
                unread,
                evidence,
                cleared,
                judged,
            )
        if breaches or missing or uncovered:
            # One alarm per CronJob: a failed Job says more than the missing success it causes.
            lines = {
                subject: f"{subject}: {why[:_DETAIL_LIMIT]}"
                for subject, why in missing.items()
            }
            lines |= {
                subject: f"{subject}: {why[:_DETAIL_LIMIT]}"
                for subject, why in uncovered.items()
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
                (*sorted(lines), *unread),
                evidence,
                cleared,
                judged,
            )
        return self._finish(
            request,
            EnumFailedJobsOutcome.OK,
            (),
            tuple(readings),
            (),
            f"{evidence}; no Job failed inside the {self._settings.window_seconds:g}s window",
            cleared,
            judged,
        )

    def _coverage(self) -> tuple[dict[str, str], list[str]]:
        """Why each uncovered database or unread list alarms, by subject, and what was read."""
        coverage = self._settings.backup_coverage
        if coverage is None:
            return {}, []
        timeout = self._settings.timeout_seconds
        alarms: dict[str, str] = {}
        existing: set[str] | None = None
        try:
            existing = {
                str(item["metadata"]["name"])
                for item in _names(self._reader.read_namespaces(timeout), "namespaces")
            }
        except JobsUnreadableError as exc:
            alarms["backup-coverage/namespaces"] = (
                f"the namespace list cannot be read: {exc}"
            )
        images = load_database_images()
        databases: dict[str, str] = {}
        for namespace in coverage.namespaces:
            subject = f"backup-coverage/{namespace}"
            if existing is not None and namespace not in existing:
                alarms[subject] = "the declared namespace does not exist"
                continue
            try:
                databases |= _databases(
                    self._reader.read_workloads(namespace, timeout), namespace, images
                )
            except JobsUnreadableError as exc:
                alarms[subject] = f"its workload list cannot be read: {exc}"
        databases |= dict.fromkeys(coverage.outside_databases, "")
        entries = {entry.database: entry for entry in coverage.coverage}
        required = {
            f"{r.namespace}/{r.cronjob}" for r in self._settings.required_successes
        }
        exempt: list[str] = []
        for database, image in sorted(databases.items()):
            what = f"database {database}" + (
                f" ({_image_name(image)})" if image else ""
            )
            entry = entries.get(database)
            if entry is None:
                why = f"{what} has no required backup job and no exemption"
            elif entry.job and entry.job not in required:
                why = f"{what} maps to {entry.job}, not one of required_successes"
            else:
                if entry.exempt_reason:
                    exempt.append(f"{database} exempt ({entry.exempt_reason})")
                continue
            alarms[f"backup-coverage/{database}"] = why
        reading = f"backup coverage: {len(databases)} databases"
        return alarms, ["; ".join([reading, *exempt])]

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
        cleared: tuple[str, ...],
        judged: tuple[tuple[str, ...], tuple[str, ...]],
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
            cleared_subjects=cleared,
            failure=failure,
        )
        return self._deliver(request, result, judged)

    def _deliver(
        self,
        request: ModelFailedJobsCommand,
        result: ModelFailedJobsResult,
        judged: tuple[tuple[str, ...], tuple[str, ...]],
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
                    cleared_subjects=result.cleared_subjects,
                    cleared_scopes=judged[0],
                    held_subjects=judged[1],
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(d.line() for d in reply.deliveries) + tuple(
            f"cleared {key}" for key in reply.cleared
        )
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        # A subject whose Jobs are all gone is known only to the delivery: name it in the result too.
        ended = {key.removeprefix(f"{CONDITION}:") for key in reply.cleared}
        return result.model_copy(
            update={
                "delivery": entries,
                "cleared_subjects": tuple(sorted({*result.cleared_subjects, *ended})),
            }
        )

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
    "load_database_images",
    "load_topics",
]
