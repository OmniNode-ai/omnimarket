# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run stopped during the folder scan has already raised the alarm of a volume past its mark (OMN-28174).

The unit on one host was ended by its start timeout inside the class scan, run after run, and the alarms came after the
scan, so a volume past its mark wrote no ledger row and reached no channel. A scan that never returns is a run the
manager ends there: nothing after it executes.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_ports import (
    InMemoryHostDiskPublisher,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_disk_inputs import GIB, NOW, make_host, overlay_document, write_overlay

pytestmark = pytest.mark.unit


class _Stopped(BaseException):
    """The unit manager ending the process: no handler in the run may catch it."""


class _ScanThatNeverReturns(HostDiskClassReader):
    def read_classes(self, *args: Any, **kwargs: Any) -> Any:
        raise _Stopped


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


class _Channel:
    def __init__(self) -> None:
        self.posts: list[str] = []

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        self.posts.append(text)
        return ModelAlarmSendReceipt(delivered=True, message_ref=str(len(self.posts)))


class _Host:
    """One pool host with one 100 GiB volume and a page mark of 90 percent."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.paths = make_host(tmp_path)
        self.overlay = write_overlay(
            tmp_path, overlay_document(self.paths, docker=False)
        )
        self.appender = _Appender()
        self.channel = _Channel()
        self.dead: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def tick(
        self, *, at: datetime = NOW, used: int = 95, cut: bool = False
    ) -> ModelLabDiskWatermarkGrowthReading:
        reader = (
            _ScanThatNeverReturns()
            if cut
            else HostDiskClassReader(
                now=at.timestamp,
                process_references=lambda: ProcessReferences(
                    directories=[], blobs=[], commands=[]
                ),
            )
        )
        run = HandlerLabDiskWatermark(
            usage=lambda _path: Usage(100 * GIB, used * GIB, (100 - used) * GIB),
            now=lambda: at,
            home=self.tmp_path,
            classes=reader,
            publisher=InMemoryHostDiskPublisher(),
            inode_appender=self.appender,
            cleanup_units=lambda: self.dead,
            open_channel=lambda _timeout: self.channel,
        )
        return run.handle(
            ModelLabDiskWatermarkRequest(
                host_name="pool-a", overlay_file=str(self.overlay)
            )
        )

    def cut_tick(self, **moves: Any) -> None:
        with pytest.raises(_Stopped):
            self.tick(cut=True, **moves)


def test_a_scan_that_never_returns_leaves_the_alarm_of_a_volume_past_its_mark(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)

    host.cut_tick()

    (row,) = host.appender.rows
    assert "has 5 GiB free, below the 10.5 GiB free space floor" in row
    (post,) = host.channel.posts
    assert "below the 10.5 GiB free space floor" in post


def test_a_completed_run_raises_the_fault_once_and_reports_it(tmp_path: Path) -> None:
    host = _Host(tmp_path)

    (alarm,) = host.tick().disk_alarms

    assert (len(host.appender.rows), len(host.channel.posts)) == (1, 1)
    assert alarm.key.startswith("mark:")
    assert alarm.written
    assert alarm.posted
    assert alarm.row + "\n" == host.appender.rows[0]


def test_the_early_row_names_the_folder_that_grew_in_the_last_completed_scan(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.tick(at=NOW - timedelta(hours=26), used=50)
    grown = host.paths["worktrees"] / "OMN-1" / "grown"
    grown.write_bytes(os.urandom(1024 * 1024))
    host.tick(at=NOW - timedelta(hours=1), used=50)

    host.cut_tick()

    (row,) = host.appender.rows
    assert "worktrees grew most" in row
    assert "as of the last completed scan" in row


def test_a_cut_run_does_not_call_the_faults_it_did_not_judge_over(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.dead = (("onex-worktree-reconcile.service", ("three-failed-runs",)),)
    host.tick(used=50)
    assert len(host.channel.posts) == 1

    host.cut_tick(at=NOW + timedelta(hours=1))

    assert [post for post in host.channel.posts if "over:" in post] == []
    assert len(host.channel.posts) == 2  # the cleanup fault and the full volume


def test_cut_runs_end_a_cleared_mark_fault_and_raise_it_again(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.cut_tick()
    host.cut_tick(at=NOW + timedelta(hours=1), used=50)
    assert "over: mark " in host.channel.posts[-1]

    host.cut_tick(at=NOW + timedelta(hours=30), used=50)
    host.cut_tick(at=NOW + timedelta(hours=31))

    assert len(host.appender.rows) == 2
    assert len(host.channel.posts) == 3
