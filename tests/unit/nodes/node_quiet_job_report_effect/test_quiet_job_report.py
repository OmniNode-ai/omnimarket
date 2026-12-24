# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The four jobs that failed quietly on 2026-12-23 are each named, and a healthy job is not."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_quiet_job_report_effect.handlers.handler_quiet_job_report import (
    HandlerQuietJobReport,
)
from omnimarket.nodes.node_quiet_job_report_effect.models.model_quiet_job_report import (
    EnumQuietJobReason,
    ModelQuietJobReportRequest,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 23, 0, tzinfo=UTC)
DAY = 86400
HEALTHY: dict[str, Any] = {
    "last_run_at": "2026-12-23T12:00:00Z",
    "last_result": "ok",
    "last_report_at": "2026-12-23T12:00:00Z",
    "last_alarm_delivery": {"status": "delivered"},
}

FIRST_INSTALL = "daily-install-check-first-agent-machine"
SECOND_INSTALL = "daily-install-check-second-agent-machine"
WAITING_LIST = "daily-waiting-on-you-list"
CUSTOMER_CHECK = "outside-new-customer-check"

# The four recorded cases of 2026-12-23.
RECORDS: dict[str, dict[str, Any]] = {
    # A connection error for five days, its delivery suppressed.
    FIRST_INSTALL: {
        **HEALTHY,
        "last_result": "failed",
        "error": "connection error",
        "last_report_at": "2026-12-18T12:00:00Z",
        "last_alarm_delivery": {"status": "suppressed"},
    },
    # Four missed days.
    SECOND_INSTALL: {
        **HEALTHY,
        "last_run_at": "2026-12-19T12:00:00Z",
        "last_report_at": "2026-12-19T12:00:00Z",
    },
    # Zero items with no Slack or Linear login on every run.
    WAITING_LIST: {**HEALTHY, "last_report_at": None},
    # Its alarm was refused.
    CUSTOMER_CHECK: {
        **HEALTHY,
        "last_alarm_delivery": {"status": "refused", "error": "invalid_auth"},
    },
}


def _declare(directory: Path, records: dict[str, dict[str, Any] | None]) -> Path:
    jobs = []
    for name, record in records.items():
        jobs.append(
            {
                "name": name,
                "expected_interval_s": DAY,
                "quiet_after_s": 2 * DAY,
                "record_file": f"{name}.json",
            }
        )
        if record is not None:
            (directory / f"{name}.json").write_text(json.dumps(record))
    declared = directory / "jobs.yaml"
    declared.write_text(yaml.safe_dump({"jobs": jobs}))
    return declared


def _findings(declared: Path) -> dict[str, tuple[EnumQuietJobReason, ...]]:
    result = HandlerQuietJobReport().handle(
        ModelQuietJobReportRequest(correlation_id=uuid4(), now=NOW, jobs_file=declared)
    )
    assert len(result.findings) == len({finding.job for finding in result.findings})
    return {finding.job: finding.reasons for finding in result.findings}


def test_the_four_recorded_cases_are_all_named(tmp_path: Path) -> None:
    found = _findings(_declare(tmp_path, {**RECORDS, "healthy-job": HEALTHY}))

    assert set(found) == {FIRST_INSTALL, SECOND_INSTALL, WAITING_LIST, CUSTOMER_CHECK}
    assert set(found[FIRST_INSTALL]) == {
        EnumQuietJobReason.FAILED,
        EnumQuietJobReason.REPORTED_NOTHING,
        EnumQuietJobReason.ALARM_NOT_DELIVERED,
    }
    assert EnumQuietJobReason.DID_NOT_RUN in found[SECOND_INSTALL]
    assert found[WAITING_LIST] == (EnumQuietJobReason.REPORTED_NOTHING,)
    assert found[CUSTOMER_CHECK] == (EnumQuietJobReason.ALARM_NOT_DELIVERED,)


@pytest.mark.parametrize(
    "record",
    [None, {"last_run_at": "not a time"}, {"last_result": "maybe"}],
    ids=["missing", "bad-time", "bad-result"],
)
def test_a_record_that_cannot_be_read_is_a_finding(
    tmp_path: Path, record: dict[str, Any] | None
) -> None:
    found = _findings(_declare(tmp_path, {"job": record}))

    assert found == {"job": (EnumQuietJobReason.UNREADABLE_RECORD,)}


def test_a_job_with_no_run_recorded_did_not_run(tmp_path: Path) -> None:
    record = {**HEALTHY, "last_run_at": None, "last_result": None}

    found = _findings(_declare(tmp_path, {"job": record}))

    assert found == {"job": (EnumQuietJobReason.DID_NOT_RUN,)}


def test_healthy_jobs_give_no_finding(tmp_path: Path) -> None:
    assert _findings(_declare(tmp_path, {"job": HEALTHY})) == {}
