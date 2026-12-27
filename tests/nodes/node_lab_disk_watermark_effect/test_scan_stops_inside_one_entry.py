# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The class scan ends within its share even when one entry alone takes longer than that share to walk (OMN-28174).

The budget was asked only between the entries of a class root, so one large run folder was walked to its end, the unit's
start timeout ended the run inside it, and nothing was published. The clock here moves one second for each path the walk
reads, so the walk itself spends the budget.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

import pytest

from omnimarket.models.model_host_disk_reading import (
    ModelDiskClassReading,
    ModelHostDiskRead,
)
from omnimarket.nodes.node_lab_disk_watermark_effect import runtime_lab_disk_watermark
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
from omnimarket.nodes.node_lab_disk_watermark_effect.watermark_schedule import (
    render_units,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_disk_inputs import (
    GIB,
    NOW,
    READ_TOPIC,
    fake_docker,
    make_host,
    overlay_document,
    write_overlay,
)

pytestmark = pytest.mark.unit

_BUDGET_SECONDS = 20.0
_FILES_IN_THE_SLOW_ENTRY = 200


class _Clock:
    """Seconds spent reading paths under ``slow``: one per path."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, slow: Path) -> None:
        self.seconds = 0.0
        real_lstat = os.lstat

        def lstat(path: str, *, dir_fd: int | None = None) -> os.stat_result:
            if str(path).startswith(f"{slow}{os.sep}"):
                self.seconds += 1.0
            return real_lstat(path, dir_fd=dir_fd)

        monkeypatch.setattr(os, "lstat", lstat)

    def __call__(self) -> float:
        return self.seconds


@pytest.mark.parametrize("layout", ["one-flat-folder", "many-folders"])
def test_one_slow_entry_does_not_make_the_scan_run_past_its_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    paths = make_host(tmp_path)
    slow = paths["lab_run"] / "run-a"
    for index in range(_FILES_IN_THE_SLOW_ENTRY):
        folder = slow if layout == "one-flat-folder" else slow / f"d{index}"
        folder.mkdir(exist_ok=True)
        (folder / f"f{index}").write_bytes(b"x")
    clock = _Clock(monkeypatch, slow)
    publisher = InMemoryHostDiskPublisher()
    run = HandlerLabDiskWatermark(
        usage=lambda _path: Usage(100 * GIB, 50 * GIB, 50 * GIB),
        now=lambda: NOW,
        home=tmp_path,
        classes=HostDiskClassReader(
            now=NOW.timestamp,
            process_references=lambda: ProcessReferences(
                directories=[], blobs=[], commands=[]
            ),
            run_docker=fake_docker,
            monotonic=clock,
        ),
        publisher=publisher,
    )

    reading = run.handle(
        ModelLabDiskWatermarkRequest(
            host_name="pool-a",
            overlay_file=str(write_overlay(tmp_path, overlay_document(paths))),
            budget_seconds=_BUDGET_SECONDS,
        )
    )

    # One path may be read after the last look at the clock.
    assert clock.seconds <= _BUDGET_SECONDS + 1
    assert isinstance(reading.host_disk, ModelHostDiskRead)
    ((topic, event),) = publisher.published
    assert (topic, event) == (READ_TOPIC, reading.host_disk)
    classes: dict[str, ModelDiskClassReading] = {
        item.class_name: item for item in reading.host_disk.classes
    }
    assert classes["uv_cache"].status == "read"
    assert classes["lab_run"].status == "unread"
    assert classes["lab_run"].unread_reason.startswith(
        "scan budget spent after 0 of 1 entries"
    )


def test_the_unit_run_gives_the_scan_its_share_of_the_start_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The handler stops at the budget it is sent; the unit's run is what sends the contract's share."""
    sent: list[float | None] = []

    def capture(request: ModelLabDiskWatermarkRequest) -> None:
        sent.append(request.budget_seconds)
        raise ValueError("request captured")

    monkeypatch.setattr(runtime_lab_disk_watermark, "_read", capture)

    runtime_lab_disk_watermark.main(["run", "--host", "pool-a"])

    schedule = runtime_lab_disk_watermark.load_schedule()
    assert sent == [schedule.scan_budget_percent / 100 * schedule.timeout_start_seconds]


def test_the_installed_unit_command_gives_the_scan_its_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timer runs the rendered ``ExecStart``; an argument there must not change or turn off the share."""
    sent: list[float | None] = []

    def capture(request: ModelLabDiskWatermarkRequest) -> None:
        sent.append(request.budget_seconds)
        raise ValueError("request captured")

    monkeypatch.setattr(runtime_lab_disk_watermark, "_read", capture)
    schedule = runtime_lab_disk_watermark.load_schedule()
    service, _timer = render_units(
        schedule,
        "pool-a",
        python=Path("/usr/bin/python3"),
        source_root=tmp_path,
        overlay_file=tmp_path / "overlay.yaml",
        home=tmp_path,
        workspace_root=tmp_path,
        workspace_config_root=tmp_path,
    )
    (command,) = [
        line.removeprefix("ExecStart=")
        for line in service.splitlines()
        if line.startswith("ExecStart=")
    ]

    runtime_lab_disk_watermark.main(shlex.split(command)[3:])

    assert sent == [schedule.scan_budget_percent / 100 * schedule.timeout_start_seconds]
