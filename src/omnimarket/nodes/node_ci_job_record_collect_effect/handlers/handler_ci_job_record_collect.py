# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Store one record per finished job and raise one alarm per job cut at its declared limit (OMN-28197).

The store is one file per job under the unit's state directory. A record is written before its alarm, and the
alarm has its own delivered marker, so a failed delivery is retried after the runner's container is gone.
Each tick reads the logs newest first until its read budget is spent and stops starting alarm deliveries once
its alarm budget is spent, deferring what it did not reach to a later tick.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple
from uuid import NAMESPACE_URL, uuid5

import yaml

from omnimarket.handlers.declared_setting import declared_setting
from omnimarket.models.ci_job_record import ModelCiJobRecord
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.handlers.declared_limit_check import (
    contract_defaults,
    declared_below_computed,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelCiJobCollectRequest,
    ModelCiJobCollectResult,
    ModelCiJobLimitConflict,
    ModelCiRunnerPool,
    ModelCiRunnerPoolCoverage,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.protocols import (
    ProtocolDeclaredLimits,
    ProtocolWorkerLogSource,
)

_CONDITION = "ci_job_limit_hit"
#: A YAML or JSON list of pools: host, pool, container_pattern, expected_containers.
_POOLS_SETTING = "ONEX_CI_RUNNER_POOLS"

# Only the named fields leave the parser: the job message carries masked variables and tokens.
_LINE = r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)Z \w+\s+\w+\] "
_MESSAGE = re.compile(_LINE + r"Job message:", re.MULTILINE)
_RESULT = re.compile(
    _LINE + r"Job result after all job steps finish: (\w+)", re.MULTILINE
)
_CANCEL = re.compile(_LINE + r"Cancellation/Shutdown message received", re.MULTILINE)
# A job that ends while it initializes writes no result line, only these.
_COMPLETED = re.compile(
    _LINE + r"(?:Job completed\.|Raising job completed against run service)",
    re.MULTILINE,
)
_ENDED_AT_INIT = (
    (
        re.compile(_LINE + r"Job is cancelled during initialize", re.MULTILINE),
        "cancelled",
    ),
    (re.compile(_LINE + r"Job initialize failed", re.MULTILINE), "failure"),
)
_CONCLUSIONS = {
    "succeeded": "success",
    "succeededwithissues": "success",
    "failed": "failure",
    "canceled": "cancelled",
    "skipped": "skipped",
}


class WorkerLogRefusedError(ValueError):
    """A finished log that records no one job; ``reason`` is what it is counted under."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ParsedJob(NamedTuple):
    repository: str
    job: str
    display_name: str
    run_id: str
    run_attempt: str
    job_id: str
    workflow_repository: str
    workflow_path: str
    workflow_sha: str
    start: datetime
    end: datetime
    conclusion: str
    cancelled_at: datetime | None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(text + "\n", encoding="utf-8")
    temp.replace(path)


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def _load(path: Path) -> ModelCiJobRecord:
    return ModelCiJobRecord.model_validate_json(path.read_bytes())


def _observed(record: ModelCiJobRecord) -> dict[str, object]:
    """What the worker log says. The limit is looked up later and may move between two readings."""
    return record.model_dump(exclude={"declared_limit_minutes", "limit_source"})


class HandlerCiJobRecordCollect:
    def __init__(
        self,
        *,
        logs: ProtocolWorkerLogSource,
        limits: ProtocolDeclaredLimits,
        state_dir: Path,
        deliver: Callable[[ModelLabAlarmDeliveryRequest], ModelLabAlarmDeliveryResult],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._logs = logs
        self._limits = limits
        self._state_dir = state_dir
        self._deliver = deliver
        self._clock = clock

    def handle(self, request: ModelCiJobCollectRequest) -> ModelCiJobCollectResult:
        if request.probe:
            return self._tick(request)
        self._state_dir.mkdir(parents=True, exist_ok=True)
        with (self._state_dir / "tick.lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self._tick(request)
            _write(self._state_dir / "last-run.json", result.model_dump_json())
            return result

    def _tick(self, request: ModelCiJobCollectRequest) -> ModelCiJobCollectResult:
        defaults = contract_defaults()
        started = self._clock()
        read = stored = unfinished = unknown = hits = deferred = 0
        unreadable: list[str] = []
        judged: dict[Path, ModelCiJobRecord] = {}
        timeout_s = request.read_timeout_seconds
        pools, host = self._declared_pools(request)
        undeclared = str(defaults["undeclared_container_pattern"])
        conflicts: list[str] = []
        refused: Counter[str] = Counter()
        listing_failed = False
        containers: list[str] = []
        unread_containers: set[str] = set()
        logs: list[str] = []
        try:
            containers = [
                c
                for c in self._logs.containers(timeout_s=timeout_s)
                if any(
                    re.fullmatch(p, c)
                    for p in [x.container_pattern for x in pools] or [undeclared]
                )
            ]
        except OSError:
            # Stored records still alarm; every pool is reported unread.
            listing_failed = True
        for container in containers:
            try:
                files = self._logs.files(container, timeout_s=timeout_s)
            except OSError:
                # One stopping container does not stop the pass; its pool is unread.
                unread_containers.add(container)
                continue
            logs.extend(f"{container}/{file}" for file in files)
        # Newest first: a fresh cut is read before old history.
        names = sorted(
            logs,
            key=lambda name: name.rsplit("/", 1)[-1],
            reverse=True,
        )
        if request.probe:
            sample = int(defaults["probe_log_sample"])
            unread_containers.update(n.split("/", 1)[0] for n in names[sample:])
            names = names[:sample]
        for name in names:
            seen = self._state_dir / "seen" / _digest(name)
            if not request.probe and seen.exists():
                continue
            if not request.probe and self._clock() - started >= float(
                defaults["tick_read_budget_seconds"]
            ):
                deferred += 1
                unread_containers.add(name.split("/", 1)[0])
                continue
            try:
                parsed = self._parse(self._logs.read(name, timeout_s=timeout_s))
            except OSError:
                unreadable.append(name)
                unread_containers.add(name.split("/", 1)[0])
                continue
            except ValueError as exc:
                unreadable.append(name)
                refused[
                    exc.reason
                    if isinstance(exc, WorkerLogRefusedError)
                    else "undecodable"
                ] += 1
                continue
            if parsed is None:
                unfinished += 1
                continue
            read += 1
            record = self._record(parsed, timeout_s)
            unknown += record.declared_limit_minutes is None
            hits += record.ended_at_declared_limit
            path = self._record_path(record)
            held = judged.get(path) or (_load(path) if path.exists() else None)
            if held is not None and _observed(held) != _observed(record):
                # Never overwritten and never marked seen: it is refused again while the log is there.
                conflicts.append(
                    f"{record.repository}:{record.job} run {record.run_id} attempt "
                    f"{record.run_attempt} job {record.job_id} from {name}"
                )
                continue
            judged[path] = held or record
            if request.probe:
                continue
            if not path.exists():
                _write(path, record.model_dump_json())
                stored += 1
            _write(seen, name)

        raised = failed = alarms_deferred = 0
        if not request.probe:
            raised, failed, alarms_deferred = self._alarm(
                request,
                started=started,
                budget_s=float(defaults["tick_alarm_budget_seconds"]),
            )
        records = (self._stored() | judged).values()
        coverage = self._coverage(
            pools, host, containers, unread_containers, listing_failed
        )
        disputed = self._limit_conflicts(records)
        named = {(c.repository, c.job) for c in disputed}
        return ModelCiJobCollectResult(
            ran_at=request.now,
            read=read,
            stored=stored,
            unfinished=unfinished,
            unreadable=tuple(unreadable),
            unknown_limit=unknown,
            limit_hits=hits,
            alarms_raised=raised,
            alarms_failed=failed,
            deferred=deferred,
            alarms_deferred=alarms_deferred,
            declared_below_computed=declared_below_computed(
                r for r in records if (r.repository, r.job) not in named
            ),
            conflicts=tuple(conflicts),
            limit_conflicts=disputed,
            refused_by_reason=dict(sorted(refused.items())),
            pool_coverage=coverage,
            coverage_complete=bool(coverage)
            and all(entry.status == "read" for entry in coverage),
            listing_failed=listing_failed,
        )

    def _declared_pools(
        self, request: ModelCiJobCollectRequest
    ) -> tuple[tuple[ModelCiRunnerPool, ...], str | None]:
        """The request's pools, else those the runtime declares: host names stay out of this repository."""
        if request.runner_pools:
            return request.runner_pools, request.host
        declared = yaml.safe_load(declared_setting(_POOLS_SETTING)) or []
        pools = tuple(ModelCiRunnerPool.model_validate(p) for p in declared)
        return pools, request.host

    def _coverage(
        self,
        pools: tuple[ModelCiRunnerPool, ...],
        host: str | None,
        containers: list[str],
        unread: set[str],
        listing_failed: bool,
    ) -> tuple[ModelCiRunnerPoolCoverage, ...]:
        """One entry per declared pool. A pool read only in part is never ``read``."""
        if not pools:
            return (
                ModelCiRunnerPoolCoverage(
                    host="undeclared",
                    pool="undeclared",
                    status="unread",
                    containers_found=len(containers),
                    expected_containers=0,
                    reason="pools_not_declared",
                ),
            )
        members = {
            p: [c for c in containers if re.fullmatch(p.container_pattern, c)]
            for p in pools
        }
        here = {host} if host else {p.host for p, found in members.items() if found}
        entries: list[ModelCiRunnerPoolCoverage] = []
        for pool, found in members.items():
            status: Literal["read", "missing", "unread"] = "unread"
            reason = ""
            if listing_failed:
                reason = "container_listing_failed"
            elif pool.host not in here:
                reason = "host_not_read"
            elif unread.intersection(found):
                reason = "logs_not_all_read"
            elif len(found) < pool.expected_containers:
                status, reason = "missing", "containers_not_running"
            else:
                status = "read"
            entries.append(
                ModelCiRunnerPoolCoverage(
                    host=pool.host,
                    pool=pool.pool,
                    status=status,
                    containers_found=len(found),
                    expected_containers=pool.expected_containers,
                    reason=reason,
                )
            )
        return tuple(entries)

    def _limit_conflicts(
        self, records: Iterable[ModelCiJobRecord]
    ) -> tuple[ModelCiJobLimitConflict, ...]:
        """Jobs whose newest runs with a known limit end together and declare different limits."""
        jobs: dict[tuple[str, str], list[ModelCiJobRecord]] = {}
        for record in records:
            if record.declared_limit_minutes is not None:
                jobs.setdefault((record.repository, record.job), []).append(record)
        conflicts: list[ModelCiJobLimitConflict] = []
        for (repository, job), runs in sorted(jobs.items()):
            end = max(r.end for r in runs)
            limits = {
                r.declared_limit_minutes
                for r in runs
                if r.end == end and r.declared_limit_minutes is not None
            }
            if len(limits) > 1:
                conflicts.append(
                    ModelCiJobLimitConflict(
                        repository=repository,
                        job=job,
                        end=end,
                        declared_limit_minutes=tuple(sorted(limits)),
                    )
                )
        return tuple(conflicts)

    @staticmethod
    def _when(text: str) -> datetime:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)

    @staticmethod
    def _context(value: Any) -> dict[str, Any]:
        """The runner's ``{"t": 2, "d": [{"k":, "v":}]}`` dictionary as a dict."""
        return {entry["k"]: entry["v"] for entry in value["d"]}

    def _end_of(self, text: str) -> tuple[datetime, str] | None:
        """When and how the job ended; None while it runs."""
        result = _RESULT.search(text)
        if result is not None:
            conclusion = _CONCLUSIONS.get(result.group(2).lower())
            if conclusion is None:
                raise WorkerLogRefusedError("unknown_result")
            return self._when(result.group(1)), conclusion
        completed = _COMPLETED.search(text)
        if completed is None:
            return None
        for marker, conclusion in _ENDED_AT_INIT:
            if marker.search(text):
                return self._when(completed.group(1)), conclusion
        raise WorkerLogRefusedError("no_result")

    def _parse(self, text: str) -> ParsedJob | None:
        """The finished job this log records; None while it runs. A refused log raises WorkerLogRefusedError."""
        messages = list(_MESSAGE.finditer(text))
        if len(messages) > 1:
            raise WorkerLogRefusedError("two_identities")
        if not messages:
            if _RESULT.search(text) or _COMPLETED.search(text):
                raise WorkerLogRefusedError("no_identity")
            return None
        ended = self._end_of(text)
        if ended is None:
            return None
        message = messages[0]
        try:
            body, _ = json.JSONDecoder().raw_decode(
                text, text.index("{", message.end())
            )
        except ValueError:
            # The decoder's error quotes the body, so it is dropped.
            raise WorkerLogRefusedError("bad_job_message") from None
        try:
            github = self._context(body["contextData"]["github"])
            job = self._context(body["contextData"]["job"])
            cancel = _CANCEL.search(text)
            parsed = ParsedJob(
                repository=str(github["repository"] or ""),
                job=str(body["variables"]["system.github.job"]["value"] or ""),
                display_name=str(body.get("jobDisplayName", "")),
                run_id=str(github["run_id"] or ""),
                run_attempt=str(github.get("run_attempt", "1")),
                job_id=str(job["check_run_id"] or "").removesuffix(".0"),
                workflow_repository=str(job["workflow_repository"]),
                workflow_path=str(job["workflow_file_path"]),
                workflow_sha=str(job["workflow_sha"]),
                start=self._when(message.group(1)),
                end=ended[0],
                conclusion=ended[1],
                cancelled_at=self._when(cancel.group(1)) if cancel else None,
            )
        except (KeyError, TypeError):
            # The message body is never quoted.
            raise WorkerLogRefusedError("no_identity") from None
        if not (parsed.repository and parsed.job and parsed.run_id and parsed.job_id):
            raise WorkerLogRefusedError("no_identity")
        return parsed

    def _record(self, parsed: ParsedJob, timeout_s: float) -> ModelCiJobRecord:
        limit = self._limits.declared(
            repository=parsed.workflow_repository,
            path=parsed.workflow_path,
            sha=parsed.workflow_sha,
            job=parsed.job,
            timeout_s=timeout_s,
        )
        return ModelCiJobRecord(
            repository=parsed.repository,
            job=parsed.job,
            start=parsed.start,
            end=parsed.end,
            conclusion=parsed.conclusion,
            declared_limit_minutes=limit.minutes,
            limit_source=limit.source,
            cancelled_at=parsed.cancelled_at,
            run_id=parsed.run_id,
            run_attempt=parsed.run_attempt,
            job_id=parsed.job_id,
            display_name=parsed.display_name,
        )

    def _stored(self) -> dict[Path, ModelCiJobRecord]:
        return {
            path: _load(path) for path in (self._state_dir / "records").glob("*.json")
        }

    def _record_path(self, record: ModelCiJobRecord) -> Path:
        records = self._state_dir / "records"
        identity = (record.repository, record.run_id, record.job_id)
        # A record stored before the attempt was part of the identity keeps its name, and so its alarm mark.
        legacy = records / f"{_digest(*identity)}.json"
        if legacy.exists() and _load(legacy).run_attempt == record.run_attempt:
            return legacy
        return records / f"{_digest(*identity, record.run_attempt)}.json"

    def _alarm(
        self, request: ModelCiJobCollectRequest, *, started: float, budget_s: float
    ) -> tuple[int, int, int]:
        """Deliver every recent limit hit that has no delivered marker, within the alarm budget."""
        raised = failed = deferred = 0
        oldest = request.now - timedelta(hours=request.alarm_max_age_hours)
        for path in sorted((self._state_dir / "records").glob("*.json")):
            marker = self._state_dir / "alarmed" / path.stem
            if marker.exists():
                continue
            record = _load(path)
            if not record.ended_at_declared_limit or record.end < oldest:
                continue
            if self._clock() - started >= budget_s:
                deferred += 1
                continue
            if self._send(record):
                _write(marker, request.now.isoformat())
                raised += 1
            else:
                failed += 1
        return raised, failed, deferred

    def _send(self, record: ModelCiJobRecord) -> bool:
        subject = f"{record.repository}:{record.job}:{record.job_id}"
        if record.run_attempt != "1":
            subject += f":attempt-{record.run_attempt}"
        ran = (record.end - record.start).total_seconds() / 60
        result = self._deliver(
            ModelLabAlarmDeliveryRequest(
                correlation_id=str(uuid5(NAMESPACE_URL, f"{_CONDITION}/{subject}")),
                condition=_CONDITION,
                outcome=EnumDeliveryCondition.ALARM,
                alarms=(
                    ModelLabAlarm(
                        condition=_CONDITION,
                        subject=subject,
                        detail=(
                            f"CI job {record.job} of {record.repository} was cut at its declared limit of "
                            f"{record.declared_limit_minutes} min after {ran:.1f} min (run {record.run_id}, "
                            f"job {record.job_id})"
                        ),
                    ),
                ),
                evidence=f"runner worker log; limit read from {record.limit_source}",
            )
        )
        # SUPPRESSED is the delivery's answer for a subject it already posted.
        return any(
            d.channel in (EnumDeliveryStep.DELIVERED, EnumDeliveryStep.SUPPRESSED)
            for d in result.deliveries
        )
