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
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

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
from omnimarket.nodes.node_ci_job_record_collect_effect.handlers.worker_log_parse import (
    ParsedJob,
    parse_worker_log,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelCiJobCollectRequest,
    ModelCiJobCollectResult,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.protocols import (
    ProtocolDeclaredLimits,
    ProtocolWorkerLogSource,
)

_CONDITION = "ci_job_limit_hit"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(text + "\n", encoding="utf-8")
    temp.replace(path)


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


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
        # Newest first: a fresh cut is read before old history.
        names = sorted(
            self._logs.names(timeout_s=timeout_s),
            key=lambda name: name.rsplit("/", 1)[-1],
            reverse=True,
        )
        if request.probe:
            names = names[: int(defaults["probe_log_sample"])]
        for name in names:
            seen = self._state_dir / "seen" / _digest(name)
            if not request.probe and seen.exists():
                continue
            if not request.probe and self._clock() - started >= float(
                defaults["tick_read_budget_seconds"]
            ):
                deferred += 1
                continue
            try:
                parsed = parse_worker_log(self._logs.read(name, timeout_s=timeout_s))
            except (OSError, ValueError):
                unreadable.append(name)
                continue
            if parsed is None:
                unfinished += 1
                continue
            read += 1
            record = self._record(parsed, timeout_s)
            unknown += record.declared_limit_minutes is None
            hits += record.ended_at_declared_limit
            path = self._record_path(record)
            judged[path] = record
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
                (self._stored() | judged).values()
            ),
        )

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
            path: ModelCiJobRecord.model_validate_json(path.read_bytes())
            for path in (self._state_dir / "records").glob("*.json")
        }

    def _record_path(self, record: ModelCiJobRecord) -> Path:
        name = _digest(record.repository, record.run_id, record.job_id)
        return self._state_dir / "records" / f"{name}.json"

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
            record = ModelCiJobRecord.model_validate_json(path.read_bytes())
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
