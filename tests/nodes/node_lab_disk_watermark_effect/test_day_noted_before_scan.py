"""A run stopped during the folder scan has already noted its day and judged the day before (OMN-28174).

The unit on one host was ended by its start timeout inside the class scan, run after run, and the day note came after the
scan, so the day file held a handful of readings. A scan that never returns is a run the manager ends there: nothing after
it executes.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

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
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_disk_inputs import (
    GIB,
    NOW,
    make_host,
    overlay_document,
    write_overlay,
)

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


def _overlay(tmp_path: Path) -> Path:
    document: dict[str, Any] = overlay_document(make_host(tmp_path), docker=False)
    document["hosts"][0]["day_verdict"] = {
        "hosts": ["pool-a"],
        "read_command": ["false"],
        "timeout_seconds": 5,
        "ticket": "OMN-28174",
    }
    return write_overlay(tmp_path, document)


def _handler(
    tmp_path: Path, classes: HostDiskClassReader, appender: _Appender
) -> HandlerLabDiskWatermark:
    return HandlerLabDiskWatermark(
        usage=lambda _path: Usage(100 * GIB, 50 * GIB, 50 * GIB),
        now=lambda: NOW,
        home=tmp_path,
        classes=classes,
        publisher=InMemoryHostDiskPublisher(),
        inode_appender=appender,
    )


def _request(tmp_path: Path) -> ModelLabDiskWatermarkRequest:
    return ModelLabDiskWatermarkRequest(
        host_name="pool-a", overlay_file=str(_overlay(tmp_path))
    )


def _readings(tmp_path: Path) -> int:
    text = (tmp_path / "state" / "pool-a.json.days.json").read_text()
    return int(json.loads(text)["days"][NOW.strftime("%Y-%m-%d")]["readings"])


def test_a_run_that_completes_counts_its_reading_once(tmp_path: Path) -> None:
    reader = HostDiskClassReader(
        now=NOW.timestamp,
        process_references=lambda: ProcessReferences(
            directories=[], blobs=[], commands=[]
        ),
    )

    _handler(tmp_path, reader, _Appender()).handle(_request(tmp_path))

    assert _readings(tmp_path) == 1


def test_a_scan_that_never_returns_leaves_the_reading_and_the_verdict(
    tmp_path: Path,
) -> None:
    appender = _Appender()
    run = _handler(tmp_path, _ScanThatNeverReturns(), appender)

    with pytest.raises(_Stopped):
        run.handle(_request(tmp_path))

    state = tmp_path / "state"
    assert _readings(tmp_path) == 1
    yesterday = (NOW - timedelta(days=1)).strftime("%Y-%m-%d")
    verdicts = json.loads((state / "pool-a.json.day-verdicts.json").read_text())
    assert list(verdicts) == [yesterday]
    assert [row for row in appender.rows if f"disk-day={yesterday}" in row]
