# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read each declared job's own record and report the quiet failures (OMN-28248).

The declared list and its limits are the node contract's ``quiet_job_report`` block. A job whose
record is missing or does not validate is a finding, never a healthy job. The declared list and the reader
come from the container.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from omnimarket.nodes.node_quiet_job_report_effect.models.model_quiet_job_report import (
    EnumQuietJobReason,
    ModelDeclaredJob,
    ModelJobRecord,
    ModelQuietJobFinding,
    ModelQuietJobReportDeclaration,
    ModelQuietJobReportRequest,
    ModelQuietJobReportResult,
)
from omnimarket.nodes.node_quiet_job_report_effect.protocols.protocol_job_record_reader import (
    ProtocolJobRecordReader,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
READER_PROTOCOL: type[Any] = ProtocolJobRecordReader


def _judge(
    job: ModelDeclaredJob, record: ModelJobRecord | None, now: datetime
) -> ModelQuietJobFinding | None:
    if record is None:
        return ModelQuietJobFinding(
            job_id=job.job_id,
            reasons=(EnumQuietJobReason.UNREADABLE_RECORD,),
            detail="no readable record",
        )
    found: list[tuple[EnumQuietJobReason, str]] = []
    limit = timedelta(seconds=job.expected_interval_seconds + job.grace_seconds)
    if now - record.last_run_at > limit:
        found.append(
            (
                EnumQuietJobReason.DID_NOT_RUN,
                f"last ran {record.last_run_at.isoformat()}",
            )
        )
    if record.last_result == "failed":
        said = f": {record.last_detail}" if record.last_detail else ""
        found.append((EnumQuietJobReason.FAILED, f"last run failed{said}"))
    if job.max_silent_seconds is not None and (
        record.last_report_at is None
        or now - record.last_report_at > timedelta(seconds=job.max_silent_seconds)
    ):
        since = (
            "it never has"
            if record.last_report_at is None
            else f"last report {record.last_report_at.isoformat()}"
        )
        found.append(
            (EnumQuietJobReason.REPORTED_NOTHING, f"reported nothing, {since}")
        )
    alarm = record.last_alarm
    if alarm.status in ("refused", "suppressed"):
        said = f": {alarm.detail}" if alarm.detail else ""
        found.append(
            (EnumQuietJobReason.ALARM_NOT_DELIVERED, f"alarm {alarm.status}{said}")
        )
    if not found:
        return None
    return ModelQuietJobFinding(
        job_id=job.job_id,
        reasons=tuple(reason for reason, _ in found),
        detail="; ".join(text for _, text in found),
    )


class HandlerQuietJobReport:
    """Judge every declared job against its own record."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelQuietJobReportRequest) -> ModelQuietJobReportResult:
        declaration: ModelQuietJobReportDeclaration = self._container.get_service(
            ModelQuietJobReportDeclaration
        )
        reader: ProtocolJobRecordReader = self._container.get_service(READER_PROTOCOL)
        jobs = declaration.jobs
        judged = (_judge(job, reader.read(job), request.now) for job in jobs)
        return ModelQuietJobReportResult(
            correlation_id=request.correlation_id,
            checked=tuple(job.job_id for job in jobs),
            findings=tuple(finding for finding in judged if finding is not None),
        )
