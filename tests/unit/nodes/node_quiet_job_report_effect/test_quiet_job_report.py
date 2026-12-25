# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Jobs that must report: the four recorded quiet failures of 2026-12-23 are all named (OMN-28248).

The declared job list is the node contract's own. The records below restate what was read on 2026-12-23: a daily
install check that stopped with a connection error for five days with its delivery suppressed, the same check on a
second machine that missed four days, a daily waiting-on-you list that reported nothing on every run, and an outside
new-customer check whose alarm was refused with invalid_auth.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_quiet_job_report_effect.handlers.handler_quiet_job_report import (
    HandlerQuietJobReport,
)
from omnimarket.nodes.node_quiet_job_report_effect.models.model_quiet_job_report import (
    EnumQuietJobReason,
    ModelDeclaredJob,
    ModelJobRecord,
    ModelLastAlarm,
    ModelQuietJobReportRequest,
)
from omnimarket.nodes.node_quiet_job_report_effect.runtime_quiet_job_report import (
    FileJobRecordReader,
    build_container,
    load_declaration,
    main,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)
DAY = timedelta(days=1)


class Records:
    """An in-memory record reader; a job with no entry has no readable record."""

    def __init__(self, records: dict[str, ModelJobRecord]) -> None:
        self.records = records

    def read(self, job: ModelDeclaredJob) -> ModelJobRecord | None:
        return self.records.get(job.job_id)


def ran(ago: timedelta, **extra: object) -> ModelJobRecord:
    values: dict[str, object] = {
        "last_run_at": NOW - ago,
        "last_result": "ok",
        "last_report_at": NOW - ago,
        "last_alarm": ModelLastAlarm(status="none"),
    }
    values.update(extra)
    return ModelJobRecord.model_validate(values)


def recorded_cases() -> dict[str, ModelJobRecord]:
    return {
        "install-check-agent-machine": ran(
            timedelta(hours=2),
            last_result="failed",
            last_detail="connection error",
            last_report_at=NOW - 5 * DAY,
            last_alarm=ModelLastAlarm(status="suppressed"),
        ),
        "install-check-second-machine": ran(4 * DAY),
        "waiting-on-you-list": ran(timedelta(hours=3), last_report_at=None),
        "new-customer-check": ran(
            timedelta(hours=1),
            last_result="failed",
            last_alarm=ModelLastAlarm(status="refused", detail="invalid_auth"),
        ),
    }


def report(
    records: dict[str, ModelJobRecord],
) -> dict[str, tuple[EnumQuietJobReason, ...]]:
    container = asyncio.run(build_container(load_declaration(), Records(records)))
    handler = HandlerQuietJobReport(container)
    result = handler.handle(ModelQuietJobReportRequest(correlation_id=uuid4(), now=NOW))
    assert len(result.findings) == len({item.job_id for item in result.findings})
    return {item.job_id: item.reasons for item in result.findings}


def test_the_four_recorded_cases_are_all_named() -> None:
    found = report(recorded_cases())
    assert set(found) == set(recorded_cases())
    assert EnumQuietJobReason.FAILED in found["install-check-agent-machine"]
    assert (
        EnumQuietJobReason.ALARM_NOT_DELIVERED in found["install-check-agent-machine"]
    )
    assert found["install-check-second-machine"] == (
        EnumQuietJobReason.DID_NOT_RUN,
        EnumQuietJobReason.REPORTED_NOTHING,
    )
    assert found["waiting-on-you-list"] == (EnumQuietJobReason.REPORTED_NOTHING,)
    assert EnumQuietJobReason.ALARM_NOT_DELIVERED in found["new-customer-check"]


def healthy() -> dict[str, ModelJobRecord]:
    return {name: ran(timedelta(hours=1)) for name in recorded_cases()}


def test_healthy_records_give_no_finding() -> None:
    assert report(healthy()) == {}


def test_a_delivered_alarm_is_not_a_finding_on_its_own() -> None:
    records = healthy()
    records["new-customer-check"] = ran(
        timedelta(hours=1), last_alarm=ModelLastAlarm(status="delivered")
    )
    assert report(records) == {}


@pytest.mark.parametrize(
    ("ago", "expected"), [(timedelta(hours=29), False), (timedelta(hours=31), True)]
)
def test_the_run_age_limit_is_the_interval_plus_grace(
    ago: timedelta, expected: bool
) -> None:
    records = healthy()
    records["install-check-second-machine"] = ran(ago, last_report_at=NOW)
    assert ("install-check-second-machine" in report(records)) is expected


def test_a_job_with_no_record_is_a_finding_and_never_healthy() -> None:
    records = healthy()
    del records["new-customer-check"]
    assert report(records) == {
        "new-customer-check": (EnumQuietJobReason.UNREADABLE_RECORD,)
    }


def test_file_reader_reads_one_record_per_job_and_rejects_a_broken_one(
    tmp_path: Path,
) -> None:
    job = ModelDeclaredJob(job_id="a-job", expected_interval_seconds=60)
    reader = FileJobRecordReader(tmp_path)
    assert reader.read(job) is None
    (tmp_path / "a-job.json").write_text("not json", encoding="utf-8")
    assert reader.read(job) is None
    (tmp_path / "a-job.json").write_text(
        json.dumps({"last_run_at": NOW.isoformat(), "last_result": "ok"}),
        encoding="utf-8",
    )
    record = reader.read(job)
    assert record is not None
    assert record.last_run_at == NOW


def test_an_empty_declared_list_is_refused() -> None:
    with pytest.raises(ValueError, match="jobs"):
        load_declaration("quiet_job_report:\n  records_dir: /nowhere\n  jobs: []\n")


def test_the_runtime_reads_the_record_files_and_prints_the_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, record in recorded_cases().items():
        (tmp_path / f"{name}.json").write_text(
            record.model_dump_json(), encoding="utf-8"
        )
    assert main(["--records-dir", str(tmp_path), "--now", NOW.isoformat()]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert {item["job_id"] for item in printed["findings"]} == set(recorded_cases())
