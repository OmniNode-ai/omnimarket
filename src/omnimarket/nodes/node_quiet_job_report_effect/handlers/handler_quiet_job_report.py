# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the declared jobs and reports the ones that failed quietly."""

from __future__ import annotations

import yaml

from omnimarket.nodes.node_quiet_job_report_effect.models.model_quiet_job_report import (
    EnumQuietJobReason,
    ModelQuietJobFinding,
    ModelQuietJobList,
    ModelQuietJobRecord,
    ModelQuietJobReportRequest,
    ModelQuietJobReportResult,
)


class HandlerQuietJobReport:
    """Reads the declared job list and its records, returning findings."""

    def handle(self, request: ModelQuietJobReportRequest) -> ModelQuietJobReportResult:
        raw = yaml.safe_load(request.jobs_file.read_text(encoding="utf-8"))
        job_list = ModelQuietJobList.model_validate(raw)

        findings: list[ModelQuietJobFinding] = []
        jobs_read = 0

        for job in job_list.jobs:
            record_path = request.jobs_file.parent / job.record_file
            try:
                record = ModelQuietJobRecord.model_validate_json(
                    record_path.read_text(encoding="utf-8")
                )
            except (OSError, ValueError) as exc:
                findings.append(
                    ModelQuietJobFinding(
                        job=job.name,
                        reasons=(EnumQuietJobReason.UNREADABLE_RECORD,),
                        detail=f"record not read: {type(exc).__name__}",
                    )
                )
                continue

            jobs_read += 1

            if record.last_run_at is None:
                findings.append(
                    ModelQuietJobFinding(
                        job=job.name,
                        reasons=(EnumQuietJobReason.DID_NOT_RUN,),
                        detail="no run recorded",
                    )
                )
                continue

            reasons: list[EnumQuietJobReason] = []
            detail_parts: list[str] = []

            elapsed_since_run = (request.now - record.last_run_at).total_seconds()
            if elapsed_since_run > job.expected_interval_s:
                reasons.append(EnumQuietJobReason.DID_NOT_RUN)

            if record.last_result == "failed":
                reasons.append(EnumQuietJobReason.FAILED)
                if record.error:
                    detail_parts.append(record.error)

            if (
                record.last_report_at is None
                or (request.now - record.last_report_at).total_seconds()
                > job.quiet_after_s
            ):
                reasons.append(EnumQuietJobReason.REPORTED_NOTHING)

            if (
                record.last_alarm_delivery is not None
                and record.last_alarm_delivery.status in ("refused", "suppressed")
            ):
                reasons.append(EnumQuietJobReason.ALARM_NOT_DELIVERED)
                detail_parts.append(record.last_alarm_delivery.status)
                if record.last_alarm_delivery.error:
                    detail_parts.append(record.last_alarm_delivery.error)

            if reasons:
                findings.append(
                    ModelQuietJobFinding(
                        job=job.name,
                        reasons=tuple(reasons),
                        detail=" ".join(detail_parts),
                    )
                )

        return ModelQuietJobReportResult(
            correlation_id=request.correlation_id,
            jobs_read=jobs_read,
            findings=tuple(findings),
        )
