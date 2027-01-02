# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reading whose job reading failed raises one jobs_unread alarm."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.model_host_disk_decision import (
    EnumHostDiskAlarmKind,
    ModelHostDiskDecisionRequest,
    ModelHostDiskHostReading,
    ModelHostDiskPolicy,
)
from omnimarket.models.model_host_disk_reading import (
    ModelDiskClassReading,
    ModelHostDiskRead,
    ModelHostDiskVolume,
)
from omnimarket.nodes.node_host_disk_decision_compute.handlers.handler_host_disk_decision import (
    decide_host_disk,
)
from omnimarket.nodes.node_host_disk_orchestrator.handlers.run_state import (
    InMemoryHostDiskRows,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelJobReadingSettings,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
PATTERN = r"rlane-(?P<job>\d+)-[0-9a-f]{6}(?:\.ctx)?"


def _settings(**changes: Any) -> ModelJobReadingSettings:
    values: dict[str, Any] = {
        "classes": ("lab_run",),
        "job_name_patterns": (PATTERN,),
        "ledger_reader": "host-retention",
        "ledger_window_hours": 720,
        "folder_scan_seconds": 60,
        "git_timeout_seconds": 30,
        "total_scan_seconds": 300,
        "skip_folder_names": ("node_modules",),
    }
    return ModelJobReadingSettings(**(values | changes))


def _reading(
    *,
    jobs_unread: bool = False,
    read_at: datetime | None = None,
    used_bytes: int = 500,
) -> ModelHostDiskHostReading:
    return ModelHostDiskHostReading(
        host_name="host-a",
        read_at=read_at or NOW,
        volumes=(
            ModelHostDiskVolume(
                path="/",
                total_bytes=1000,
                used_bytes=used_bytes,
                free_bytes=1000 - used_bytes,
            ),
        ),
        classes=(
            ModelDiskClassReading(
                class_name="lab_run", volume_path="/", status="read", total_bytes=0
            ),
        ),
        ended_jobs=(),
        open_jobs=(),
        jobs_unread=jobs_unread,
    )


def _policy() -> ModelHostDiskPolicy:
    return ModelHostDiskPolicy.model_validate(
        {
            "defaults": {
                "floor_free_bytes": 100,
                "volume_path": "/",
                "classes": {},
            },
            "hosts": {"host-a": {}},
            "max_reading_age_seconds": 3600,
            "fill": None,
        }
    )


def _decide(reading: ModelHostDiskHostReading) -> Any:
    return decide_host_disk(
        ModelHostDiskDecisionRequest(now=NOW, policy=_policy(), readings=(reading,))
    )


def test_jobs_unread_unread_gives_exactly_one_alarm_and_read_gives_none() -> None:
    unread = _decide(_reading(jobs_unread=True))
    alarms = [a for a in unread.alarms if a.kind is EnumHostDiskAlarmKind.JOBS_UNREAD]
    assert len(alarms) == 1
    alarm = alarms[0]
    assert alarm.host_name == "host-a"
    assert (
        alarm.detail == "the work record of host host-a could not be read; "
        "no folder is judged by its job"
    )
    assert alarm.floor_free_bytes == 100
    assert alarm.reading_age_seconds == 0
    assert alarm.reading_read_at == NOW
    assert alarm.idempotency_key == f"host-a|jobs_unread|{NOW.isoformat()}"
    read = _decide(_reading(jobs_unread=False))
    assert not any(a.kind is EnumHostDiskAlarmKind.JOBS_UNREAD for a in read.alarms)


def test_jobs_unread_same_reading_with_and_without_field_gives_same_rest() -> None:
    without = _decide(_reading(jobs_unread=False, used_bytes=950))
    assert [a.kind for a in without.alarms] == [EnumHostDiskAlarmKind.UNDER_FLOOR]
    with_field = _decide(_reading(jobs_unread=True, used_bytes=950))
    assert with_field.commands == without.commands
    assert with_field.fills == without.fills
    assert [
        a for a in with_field.alarms if a.kind is not EnumHostDiskAlarmKind.JOBS_UNREAD
    ] == list(without.alarms)
    assert {a.kind for a in with_field.alarms} == {
        EnumHostDiskAlarmKind.JOBS_UNREAD,
        EnumHostDiskAlarmKind.UNDER_FLOOR,
    }


def test_jobs_unread_stale_reading_gives_only_stale_alarm() -> None:
    stale = _decide(_reading(jobs_unread=True, read_at=NOW - timedelta(seconds=7200)))
    assert len(stale.alarms) == 1
    assert stale.alarms[0].kind is EnumHostDiskAlarmKind.STALE_READING


def test_jobs_unread_idempotency_key_is_stable_for_same_reading() -> None:
    first = _decide(_reading(jobs_unread=True))
    second = _decide(_reading(jobs_unread=True))
    later = _decide(_reading(jobs_unread=True, read_at=NOW - timedelta(seconds=60)))

    def keys(d: Any) -> list[str]:
        return [
            a.idempotency_key
            for a in d.alarms
            if a.kind is EnumHostDiskAlarmKind.JOBS_UNREAD
        ]

    assert keys(first) == keys(second)
    assert keys(first) != keys(later)


def test_jobs_unread_field_survives_record_read_and_snapshot() -> None:
    rows = InMemoryHostDiskRows()
    rows.record_read(
        ModelHostDiskRead(
            correlation_id="c1",
            host_name="host-a",
            read_at=NOW,
            volumes=(
                ModelHostDiskVolume(
                    path="/", total_bytes=1000, used_bytes=500, free_bytes=500
                ),
            ),
            classes=(
                ModelDiskClassReading(
                    class_name="lab_run", volume_path="/", status="read", total_bytes=0
                ),
            ),
            jobs_unread=True,
        )
    )
    snapshot = rows.snapshot()
    assert len(snapshot) == 1
    assert snapshot[0].jobs_unread is True


def test_jobs_unread_dump_without_field_has_no_key() -> None:
    read = ModelHostDiskRead(
        correlation_id="c1",
        host_name="host-a",
        read_at=NOW,
        volumes=(
            ModelHostDiskVolume(
                path="/", total_bytes=1000, used_bytes=500, free_bytes=500
            ),
        ),
        classes=(
            ModelDiskClassReading(
                class_name="lab_run", volume_path="/", status="read", total_bytes=0
            ),
        ),
    )
    dumped = read.model_dump()
    assert "jobs_unread" not in dumped
    unread = read.model_copy(update={"jobs_unread": True})
    dumped_unread = unread.model_dump()
    assert dumped_unread["jobs_unread"] is True
    without_key = {
        key: value for key, value in dumped_unread.items() if key != "jobs_unread"
    }
    assert without_key == dumped


def _row() -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(class_roots=())


class _Rows:
    def __init__(self, *, unread: bool) -> None:
        self.unread = unread

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        if self.unread:
            raise LedgerReadError("unread")
        return ("open-claims since=x claims=0 open=0",)

    def rows(
        self, *, reader: str, window_hours: int, **filters: Any
    ) -> tuple[str, ...]:
        return ()


def test_jobs_unread_watermark_handler_answers_true_when_record_cannot_be_read() -> (
    None
):
    handler = HandlerLabDiskWatermark(ledger_rows_from=lambda _: _Rows(unread=True))
    result = handler._read_jobs(_row(), _settings(), (), interval_seconds=300)
    assert result[-1] is True


def test_jobs_unread_watermark_handler_answers_false_when_record_can_be_read() -> None:
    handler = HandlerLabDiskWatermark(ledger_rows_from=lambda _: _Rows(unread=False))
    result = handler._read_jobs(_row(), _settings(), (), interval_seconds=300)
    assert result[-1] is False
