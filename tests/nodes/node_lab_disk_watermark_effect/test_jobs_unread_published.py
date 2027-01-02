# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The published host disk read carries jobs_unread from the ledger read."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.model_host_disk_reading import ModelHostDiskRead
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelJobReadingSettings,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError
from tests.nodes.node_lab_disk_watermark_effect.host_disk_inputs import (
    NOW,
    fake_docker,
    make_host,
    overlay_document,
    write_overlay,
)

pytestmark = pytest.mark.unit

PATTERN = r"rlane-(?P<job>\d+)-[0-9a-f]{6}(?:\.ctx)?"


def _settings() -> ModelJobReadingSettings:
    return ModelJobReadingSettings(
        classes=("lab_run",),
        job_name_patterns=(PATTERN,),
        ledger_reader="host-retention",
        ledger_window_hours=720,
        folder_scan_seconds=60,
        git_timeout_seconds=30,
        total_scan_seconds=300,
        skip_folder_names=("node_modules",),
    )


class _Publisher:
    def __init__(self) -> None:
        self.published: list[Any] = []

    def publish(self, topic: str, payload: Any) -> None:
        self.published.append(payload)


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


def _published_read(tmp_path: Path, rows: _Rows) -> ModelHostDiskRead:
    paths = make_host(tmp_path)
    document = overlay_document(paths, classes=("lab_run",), docker=False)
    reading = document["reading"]
    assert isinstance(reading, dict)
    reading["job_reading"] = _settings().model_dump(mode="json")
    overlay = write_overlay(tmp_path, document)
    publisher = _Publisher()
    refs = ProcessReferences(directories=[], blobs=[], commands=[])
    handler = HandlerLabDiskWatermark(
        usage=lambda _path: Usage(100 * 1024**3, 50 * 1024**3, 50 * 1024**3),
        now=lambda: NOW,
        home=tmp_path,
        classes=HostDiskClassReader(
            now=NOW.timestamp,
            process_references=lambda: refs,
            run_docker=fake_docker,
        ),
        publisher=publisher,
        new_id=lambda: "corr-1",
        ledger_rows_from=lambda _: rows,
    )
    handler.handle(
        ModelLabDiskWatermarkRequest(overlay_file=str(overlay), host_name="pool-a")
    )
    reads = [p for p in publisher.published if isinstance(p, ModelHostDiskRead)]
    assert len(reads) == 1
    return reads[0]


def test_jobs_unread_published_when_record_cannot_be_read(tmp_path: Path) -> None:
    read = _published_read(tmp_path, _Rows(unread=True))
    assert read.jobs_unread is True


def test_jobs_unread_not_published_when_record_can_be_read(tmp_path: Path) -> None:
    read = _published_read(tmp_path, _Rows(unread=False))
    assert read.jobs_unread is False
