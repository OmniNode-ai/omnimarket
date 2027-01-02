# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A drive declared as failing is named in words by the alarm and is not read (OMN-24239).

A mounted drive with errors must not be declared as a watched volume, which would read and clean it, and must not stay
undeclared, whose alarm says only that no setting names it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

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
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
    ModelWatermarkHost,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome

pytestmark = pytest.mark.unit

GIB = 1024**3
MOUNTS = "/dev/sda1 / ext4 rw 0 0\n/dev/sdb1 /bad ext4 rw 0 0\n"
REASON = "read errors in the kernel log; a person has to replace it"


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


def _row(**extra: object) -> dict[str, object]:
    return {
        "name": "pool-a",
        "scheduler": "systemd-user",
        "reading_file": "$HOME/pool-a.json",
        "admission_floor_gb": 10,
        "volumes": [{"path": "/", "warn_percent": 80, "page_percent": 85}],
        **extra,
    }


def _run(home: Path, appender: _Appender, asked: list[str], **extra: object):
    overlay = home / "overlay.yaml"
    overlay.write_text(yaml.safe_dump({"hosts": [_row(**extra)]}))

    def usage(path: str) -> Usage:
        asked.append(path)
        return Usage(1000 * GIB, 500 * GIB, 500 * GIB)

    return HandlerLabDiskWatermark(
        usage=usage,
        home=home,
        inodes=lambda _p: InodeUsage(100, 90),
        mounts=lambda: MOUNTS,
        inode_appender=appender,
        cleanup_units=lambda: (),
        classes=HostDiskClassReader(process_references=lambda: None),
        publisher=InMemoryHostDiskPublisher(),
    ).handle(
        ModelLabDiskWatermarkRequest(host_name="pool-a", overlay_file=str(overlay))
    )


def test_a_failing_drive_is_alarmed_in_words_once_and_never_read(
    tmp_path: Path,
) -> None:
    appender = _Appender()
    asked: list[str] = []
    failing = [{"path": "/bad", "reason": REASON}]
    first = _run(tmp_path, appender, asked, failing_volumes=failing)
    (alarm,) = first.disk_alarms
    assert alarm.key == "failing:/bad"
    assert "declared as a failing drive" in alarm.text
    assert REASON in alarm.text
    assert "/bad" not in asked
    _run(tmp_path, appender, asked, failing_volumes=failing)
    assert len(appender.rows) == 1


def test_without_the_declaration_the_drive_stays_undeclared(tmp_path: Path) -> None:
    (alarm,) = _run(tmp_path, _Appender(), []).disk_alarms
    assert alarm.key == "undeclared:/bad"


def test_a_drive_cannot_be_both_watched_and_failing() -> None:
    with pytest.raises(ValidationError):
        ModelWatermarkHost.model_validate(
            _row(failing_volumes=[{"path": "/", "reason": REASON}])
        )


@pytest.mark.parametrize("reason", ["", "a | b", "a\nb"])
def test_a_reason_that_would_break_the_ledger_row_is_refused(reason: str) -> None:
    with pytest.raises(ValidationError):
        ModelWatermarkHost.model_validate(
            _row(failing_volumes=[{"path": "/bad", "reason": reason}])
        )
