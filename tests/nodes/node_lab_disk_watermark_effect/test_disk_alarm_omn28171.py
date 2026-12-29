# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk alarm (OMN-28171): one ledger row per fault until it clears, naming the owner and the folder that grew.

The recorded case: on 2026-12-22 a pool host's volume had paged to its own journal for over a day at 87 percent and a
dead cleanup unit sat hidden behind that page; no ledger row existed for either.
"""

from __future__ import annotations

import io
import uuid
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.nodes.node_lab_disk_watermark_effect import runtime_lab_disk_watermark
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    grower,
    load_disk_alarm,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 21, 11, 0, 0, tzinfo=UTC)
GIB = 1024**3
#: These volumes are 1000 GiB, so the floor stands where 85 percent used stood.
STORED_FLOOR_GB = 150.0


class _Appender:
    def __init__(self) -> None:
        self.status = "accepted"
        self.rows: list[str] = []
        self.ids: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        self.ids.append(request_id)
        return ModelAppendOutcome(status=self.status, message=request_id)


class _Host:
    """One pool host with one 1000 GiB volume; a test moves the clock, the used space and the dead units."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.at = START
        self.used = 500
        self.free_inodes = 90
        self.dead: tuple[tuple[str, tuple[str, ...]], ...] = ()
        self.appender = _Appender()
        self.overlay = home / "overlay.yaml"
        self.overlay.write_text(
            yaml.safe_dump(
                {
                    "hosts": [
                        {
                            "name": "pool-a",
                            "scheduler": "systemd-user",
                            "reading_file": "$HOME/pool-a.json",
                            "admission_floor_gb": 10,
                            "volumes": [
                                {
                                    "path": "/data",
                                    "warn_percent": 80,
                                    "page_percent": 85,
                                }
                            ],
                        }
                    ]
                }
            )
        )

    def handler(self) -> HandlerLabDiskWatermark:
        return HandlerLabDiskWatermark(
            usage=lambda _p: Usage(
                1000 * GIB, self.used * GIB, (1000 - self.used) * GIB
            ),
            now=lambda: self.at,
            home=self.home,
            inodes=lambda _p: InodeUsage(100, self.free_inodes),
            inode_appender=self.appender,
            cleanup_units=lambda: self.dead,
        )

    def tick(
        self, *, hours: float = 0, used: int | None = None
    ) -> ModelLabDiskWatermarkGrowthReading:
        self.at += timedelta(hours=hours)
        self.used = self.used if used is None else used
        return self.handler().handle(
            ModelLabDiskWatermarkRequest(
                host_name="pool-a", overlay_file=str(self.overlay)
            )
        )


def test_disk_alarm_a_healthy_host_writes_no_row(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    assert host.tick().disk_alarms == ()
    assert host.tick(hours=25, used=501).disk_alarms == ()
    assert host.appender.rows == []


def test_disk_alarm_a_full_volume_writes_one_row_until_it_clears(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.tick(used=870)
    for _ in range(5):
        host.tick(hours=5 / 60)
    (row,) = host.appender.rows
    assert row.count("\n") == 1
    assert "| FRICTION |" in row
    assert f"owner={load_disk_alarm().owner}" in row
    assert "host=pool-a" in row
    assert "/data on pool-a has 130 GiB free, below the 150 GiB free space floor" in row
    # gone for less than the quiet hours and back: the same row; gone for longer and back: a new one
    host.tick(hours=1, used=800)
    host.tick(hours=1, used=870)
    assert len(host.appender.rows) == 1
    host.tick(hours=30, used=700)
    host.tick(hours=1, used=870)
    assert len(host.appender.rows) == 2


def test_disk_alarm_a_volume_that_fills_within_three_days_alarms_before_its_mark(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.tick(used=640)
    assert host.tick(hours=12, used=700).disk_alarms == ()  # half a day is no trend
    (alarm,) = host.tick(hours=13, used=740).disk_alarms
    assert alarm.key == "growth:/data"
    assert alarm.written
    assert (
        "falls to its 150 GiB free space floor in 28 hours: it lost 100 GiB in 25 hours"
        in alarm.text
    )


def test_disk_alarm_a_dead_cleanup_unit_writes_one_row(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.dead = (("onex-worktree-reconcile.service", ("three-failed-runs",)),)
    host.tick()
    host.tick(hours=1)
    (row,) = host.appender.rows
    assert "cleanup unit onex-worktree-reconcile.service on pool-a is dead" in row


def test_disk_alarm_a_refused_append_is_tried_again_and_says_why(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.appender.status = "error"
    (alarm,) = host.tick(used=870).disk_alarms
    assert not alarm.written
    assert alarm.note.startswith("append error")
    host.appender.status = "accepted"
    (again,) = host.tick(hours=5 / 60).disk_alarms
    assert again.written


def test_disk_alarm_row_fits_the_ledger_grammar(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.tick(used=870)
    (row,) = host.appender.rows
    parsed = grammar.parse_row(row.strip())
    assert parsed is not None


def test_names_the_folder_class_that_grew_most_and_what_was_not_measured() -> None:
    baseline = (START, {"worktrees": 3 * GIB, "docker_images": 18 * GIB})
    now = {"worktrees": 17 * GIB, "docker_images": 20 * GIB}
    assert grower(baseline, now, ["lab_run"]) == (
        "worktrees grew most, 14.0 GiB; not measured: lab_run"
    )
    assert "no folder sizes from a day ago yet" in grower(None, now, [])


def test_reports_every_fault_of_one_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path)
    host.used = 870
    host.dead = (("onex-worktree-reconcile.service", ("three-failed-runs",)),)
    monkeypatch.setattr(
        runtime_lab_disk_watermark,
        "HandlerLabDiskWatermark",
        lambda **_: host.handler(),
    )
    err = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        code = runtime_lab_disk_watermark.main(
            ["run", "--host", "pool-a", "--overlay", str(host.overlay)]
        )
    assert code == 2
    assert "PAGE pool-a: /" in err.getvalue()
    assert "PAGE-CLEANUP-UNITS pool-a" in err.getvalue()
    assert "DISK-ALARM mark:/data: row written=True" in err.getvalue()
    assert "DISK-ALARM cleanup:onex-worktree-reconcile.service" in err.getvalue()


def test_disk_alarm_and_inode_alarm_send_the_request_id_the_ledger_accepts(
    tmp_path: Path,
) -> None:
    """The first live append was refused: the ledger wants the id in its dashed form, and both alarms sent it without
    dashes, so the inode alarm had never written a row either."""
    host = _Host(tmp_path)
    host.free_inodes = 5
    host.tick(used=870)
    assert len(host.appender.ids) == 2
    for request_id in host.appender.ids:
        assert str(uuid.UUID(request_id)) == request_id
