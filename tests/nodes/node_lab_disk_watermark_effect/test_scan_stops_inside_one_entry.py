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
_CLOCK_AT_START = 5000.0  # a monotonic clock does not start at zero
_FILES_IN_THE_SLOW_ENTRY = 200


class _Clock:
    """A clock that moves one second for each path read under ``slow``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, slow: Path) -> None:
        self.seconds = _CLOCK_AT_START
        real_lstat = os.lstat

        def lstat(path: str, *, dir_fd: int | None = None) -> os.stat_result:
            if str(path).startswith(f"{slow}{os.sep}"):
                self.seconds += 1.0
            return real_lstat(path, dir_fd=dir_fd)

        monkeypatch.setattr(os, "lstat", lstat)

    def __call__(self) -> float:
        return self.seconds


@pytest.mark.parametrize("layout", ["one-flat-folder", "many-folders"])
@pytest.mark.parametrize(
    ("class_name", "kept"),
    [
        ("uv_cache", "; the walks are kept for the next run"),
        ("lab_run", "; the walks are kept for the next run"),
        ("worktrees", ""),
    ],
)
def test_one_slow_entry_does_not_make_the_scan_run_past_its_share(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    layout: str,
    class_name: str,
    kept: str,
) -> None:
    paths = make_host(tmp_path)
    root = paths["uv"] / "archive-v0" if class_name == "uv_cache" else paths[class_name]
    listed = list(root.iterdir())
    slow = listed[0]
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

    # The clock is asked before each path, so not one path is read once the share is spent.
    assert clock.seconds - _CLOCK_AT_START == _BUDGET_SECONDS
    assert isinstance(reading.host_disk, ModelHostDiskRead)
    ((topic, event),) = publisher.published
    assert (topic, event) == (READ_TOPIC, reading.host_disk)
    classes: dict[str, ModelDiskClassReading] = {
        item.class_name: item for item in reading.host_disk.classes
    }
    if class_name != "uv_cache":
        assert classes["uv_cache"].status == "read"
    assert classes[class_name].status == "unread"
    assert classes[class_name].unread_reason == (
        f"scan budget spent after 0 of {len(listed)} entries{kept}"
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[float | None]:
    """The scan share of each request the unit's run makes; the run reads no disk."""
    shares: list[float | None] = []

    def capture(request: ModelLabDiskWatermarkRequest) -> None:
        shares.append(request.budget_seconds)
        raise ValueError("request captured")

    monkeypatch.setattr(runtime_lab_disk_watermark, "_read", capture)
    return shares


def _declared_share() -> float:
    schedule = runtime_lab_disk_watermark.load_schedule()
    return schedule.scan_budget_percent / 100 * schedule.timeout_start_seconds


def test_the_unit_run_gives_the_scan_its_share_of_the_start_timeout(
    sent: list[float | None],
) -> None:
    """The handler stops at the budget it is sent; the unit's run is what sends the contract's share."""
    runtime_lab_disk_watermark.main(["run", "--host", "pool-a"])

    assert sent == [_declared_share()]


def test_a_share_asked_by_hand_is_the_one_sent_and_zero_is_no_bound(
    sent: list[float | None],
) -> None:
    for share in ("7", "0"):
        runtime_lab_disk_watermark.main(
            ["run", "--host", "pool-a", "--budget-seconds", share]
        )

    assert sent == [7.0, None]


def test_the_installed_unit_command_gives_the_scan_its_share(
    tmp_path: Path, sent: list[float | None]
) -> None:
    """The timer runs the rendered ``ExecStart``; an argument there must not change or turn off the share."""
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

    assert sent == [_declared_share()]
