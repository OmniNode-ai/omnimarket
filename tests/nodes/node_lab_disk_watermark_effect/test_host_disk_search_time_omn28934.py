# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Folder checks leave part of the total time for the borrower search, so the search moves on every pass (OMN-28934).

Folders and git repositories are real, under ``tmp_path``. The clock is a number the folder check sets to the end of
the time it was given, as a check that never returns early would.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.model_host_disk_reading import (
    ModelDiskClassReading,
    ModelDiskGroup,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelJobReadingSettings,
    ModelWatermarkHost,
)
from tests.nodes.node_lab_disk_watermark_effect.test_host_disk_borrowed_and_linked_root_omn28934 import (
    FOLDER,
    HOST,
    SIZE,
    _checks,
    _pushed_clone,
    _settings,
)

pytestmark = pytest.mark.unit


def _read(
    tmp_path: Path, settings: ModelJobReadingSettings, *, overrun: float = 0.0
) -> tuple[float, Any]:
    """One reading pass whose folder check uses all its time; the time it was given and the class read."""
    root = tmp_path / "runs"
    _pushed_clone(tmp_path, root / FOLDER)
    row = ModelWatermarkHost.model_validate(
        {
            "name": HOST,
            "scheduler": "systemd-user",
            "reading_file": str(tmp_path / "reading.json"),
            "admission_floor_gb": 5,
            "volumes": [
                {"path": str(tmp_path), "warn_percent": 80, "page_percent": 90}
            ],
            "class_roots": [{"name": "lab_run", "path": str(root)}],
        }
    )
    group = ModelDiskGroup(
        package=FOLDER,
        revision="",
        copies=1,
        bytes=SIZE,
        newest_use_age_seconds=1,
        oldest_use_age_seconds=1,
        held_copies=0,
        owners=(),
    )
    reading = ModelDiskClassReading(
        class_name="lab_run",
        status="read",
        root_path=str(root),
        total_bytes=SIZE,
        entry_count=1,
        revision_count=1,
        groups=(group,),
    )
    handler: Any = _checks()
    clock = [0.0]
    handler.monotonic = lambda: clock[0]
    given: list[float] = []
    real = handler.own_work

    def slow(folder: Path, settings_: Any, **kwargs: Any) -> Any:
        given.append(kwargs["total_deadline"])
        found = real(folder, settings_, **kwargs)
        clock[0] = kwargs["total_deadline"] + overrun
        return found

    handler.own_work = slow
    classes, _, _, _ = handler._read_jobs(
        row,
        settings,
        (reading,),
        interval_seconds=300,
        borrower_search_file=tmp_path / "search.sqlite",
    )
    return given[0], classes[0]


def test_the_search_has_time_after_a_folder_check_used_all_of_its_own(
    tmp_path: Path,
) -> None:
    (tmp_path / "elsewhere").mkdir()
    settings = _settings(tmp_path / "elsewhere")

    folder_time, lab_run = _read(tmp_path, settings)

    assert folder_time == settings.total_scan_seconds * (
        1 - settings.borrower_search_share
    )
    # A finished search that found no borrower: the folder is read as holding no work of its own.
    assert lab_run.groups[0].own_work is False


def test_with_no_search_declared_the_folder_checks_keep_the_whole_time(
    tmp_path: Path,
) -> None:
    settings = _settings()

    folder_time, lab_run = _read(tmp_path, settings)

    assert folder_time == settings.total_scan_seconds
    assert lab_run.groups[0].own_work is None


def test_the_search_has_its_own_time_after_folder_checks_ran_past_theirs(
    tmp_path: Path,
) -> None:
    (tmp_path / "elsewhere").mkdir()
    settings = _settings(tmp_path / "elsewhere")

    _, lab_run = _read(tmp_path, settings, overrun=10 * settings.total_scan_seconds)

    assert (tmp_path / "search.sqlite").is_file()
    # The search finished; the local-object check had no time left, which matters only when a folder was passed over.
    assert lab_run.groups[0].own_work is False


def test_a_search_with_no_time_left_is_unfinished_and_keeps_the_clone(
    tmp_path: Path,
) -> None:
    clone = _pushed_clone(tmp_path, tmp_path / "runs" / FOLDER)
    (tmp_path / "elsewhere").mkdir()
    settings = _settings(tmp_path / "elsewhere")
    handler = _checks()
    roots = (tmp_path / "runs",)
    state = tmp_path / "search.sqlite"
    assert handler.read_borrows(roots, settings, state_file=state).complete

    handler.monotonic = lambda: 1.0
    borrows = handler.read_borrows(roots, settings, deadline=0.0, state_file=state)

    assert not borrows.complete
    assert handler.borrowed(clone.parent, borrows) is None
