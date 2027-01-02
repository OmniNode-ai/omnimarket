# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A folder another clone borrows from, or that a process works in, is never removed (OMN-28934).

Folders, git repositories, symlinks and processes are real, under ``tmp_path``; only the ledger is faked.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.models.model_host_disk_reading import (
    ModelDiskClassReading,
    ModelDiskGroup,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict import (
    HandlerHostDiskEvict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict_command import (
    HostDiskFolderChecksContainer,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskEvictInput,
    ModelHostDiskReadingSettings,
    ModelJobReadingSettings,
    ModelWatermarkHost,
)
from tests.nodes.node_lab_disk_watermark_effect.test_host_disk_evict_consumer_omn28939 import (
    HOST,
    SIZE,
    _command,
    _git,
    _Rows,
)

pytestmark = pytest.mark.unit

FOLDER = "rlane-done-abc123"


def _settings(*borrower_roots: Path) -> ModelJobReadingSettings:
    return ModelJobReadingSettings(
        classes=("lab_run",),
        job_name_patterns=(r"rlane-(?P<job>.+)-[0-9a-f]{6}(?:\.ctx)?",),
        ledger_reader="host-retention",
        ledger_window_hours=720,
        folder_scan_seconds=60,
        total_scan_seconds=200,
        git_timeout_seconds=30,
        borrower_search_roots=tuple(str(p) for p in borrower_roots),
    )


def _checks() -> HandlerLabDiskWatermark:
    return HandlerLabDiskWatermark(environ={}, ledger_rows_from=lambda _env: _Rows())


def _pushed_clone(tmp_path: Path, folder: Path) -> Path:
    """A clean clone under ``folder`` whose every commit is on its remote."""
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "--quiet")
    (seed / "kept.txt").write_text("pushed\n")
    _git(seed, "add", "kept.txt")
    _git(seed, "commit", "--quiet", "-m", "pushed")
    subprocess.run(
        ["git", "clone", "--quiet", "--bare", str(seed), str(origin)],
        env=scrub_git_location_env(),
        check=True,
        capture_output=True,
    )
    folder.mkdir(parents=True)
    clone = folder / "clone"
    subprocess.run(
        ["git", "clone", "--quiet", str(origin), str(clone)],
        env=scrub_git_location_env(),
        check=True,
        capture_output=True,
    )
    return clone


def _borrow(clone: Path, borrower: Path) -> None:
    borrower.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--quiet", "--shared", str(clone), str(borrower)],
        env=scrub_git_location_env(),
        check=True,
        capture_output=True,
    )


def _evict(root: Path, settings: ModelJobReadingSettings) -> Any:
    container: Any = HostDiskFolderChecksContainer(_checks())
    handler = HandlerHostDiskEvict(container)
    return handler.handle(
        ModelHostDiskEvictInput(
            evict=_command(FOLDER),
            host_name=HOST,
            roots={"lab_run": str(root)},
            job_reading=settings,
        )
    )


@pytest.mark.parametrize("declared", ["beside", "none"])
def test_a_clone_named_by_an_outside_alternates_file_is_kept(
    tmp_path: Path, declared: str
) -> None:
    root = tmp_path / "runs"
    clone = _pushed_clone(tmp_path, root / FOLDER)
    borrower = tmp_path / "elsewhere" / "borrower"
    _borrow(clone, borrower)
    roots = (tmp_path / "elsewhere",) if declared == "beside" else ()

    result = _evict(root, _settings(*roots))

    assert (root / FOLDER).is_dir()
    assert result.evicted_count == 0
    assert "borrow" in result.detail
    _git(borrower, "log", "--oneline")


def test_a_clone_nothing_borrows_is_removed_once_the_search_is_declared(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runs"
    _pushed_clone(tmp_path, root / FOLDER)
    (tmp_path / "elsewhere").mkdir()

    result = _evict(root, _settings(tmp_path / "elsewhere"))

    assert result.evicted_count == 1
    assert not (root / FOLDER).exists()


def test_a_borrower_search_that_cannot_be_read_keeps_the_clone(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runs"
    _pushed_clone(tmp_path, root / FOLDER)
    elsewhere = tmp_path / "elsewhere"
    closed = elsewhere / "closed"
    closed.mkdir(parents=True)
    closed.chmod(0)
    try:
        if os.access(closed, os.R_OK):
            pytest.fail("this test needs a user that file modes bind")
        result = _evict(root, _settings(elsewhere))
    finally:
        closed.chmod(0o700)

    assert (root / FOLDER).is_dir()
    assert result.evicted_count == 0


def test_a_borrowed_clone_is_read_as_own_work_and_counted(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    clone = _pushed_clone(tmp_path, root / FOLDER)
    _borrow(clone, tmp_path / "elsewhere" / "borrower")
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
    reading = ModelDiskClassReading(
        class_name="lab_run",
        status="read",
        root_path=str(root),
        total_bytes=SIZE,
        entry_count=1,
        revision_count=1,
        groups=(
            ModelDiskGroup(
                package=FOLDER,
                revision="",
                copies=1,
                bytes=SIZE,
                newest_use_age_seconds=1,
                oldest_use_age_seconds=1,
                held_copies=0,
                owners=(),
            ),
        ),
    )

    classes, _, _, _ = _checks()._read_jobs(
        row, _settings(tmp_path / "elsewhere"), (reading,), interval_seconds=300
    )

    assert classes[0].groups[0].own_work is True
    assert classes[0].kept_object_stores == 1


@contextmanager
def _working_in(folder: Path) -> Iterator[None]:
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; print(flush=True); sys.stdin.read()"],
        cwd=folder,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        process.stdout.readline()
        yield
    finally:
        process.communicate()


def test_a_folder_with_a_live_process_is_kept_under_a_symlinked_root(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real-runs"
    (real / FOLDER / "empty").mkdir(parents=True)
    linked = tmp_path / "linked-runs"
    linked.symlink_to(real, target_is_directory=True)

    with _working_in(real / FOLDER):
        result = _evict(linked, _settings())

    assert (real / FOLDER).is_dir()
    assert result.evicted_count == 0
    assert "held by a process" in result.detail


def test_the_reading_counts_a_held_folder_under_a_symlinked_root(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real-runs"
    (real / FOLDER / "empty").mkdir(parents=True)
    linked = tmp_path / "linked-runs"
    linked.symlink_to(real, target_is_directory=True)
    row = ModelWatermarkHost.model_validate(
        {
            "name": HOST,
            "scheduler": "systemd-user",
            "reading_file": str(tmp_path / "reading.json"),
            "admission_floor_gb": 5,
            "volumes": [
                {"path": str(tmp_path), "warn_percent": 80, "page_percent": 90}
            ],
            "class_roots": [{"name": "lab_run", "path": str(linked)}],
        }
    )
    reader = _checks().classes
    settings = ModelHostDiskReadingSettings(
        tolerance_percent=2,
        bus_lane="dev",
        read_topic="onex.evt.omnimarket.host-disk-read.v1",
        failed_topic="onex.evt.omnimarket.host-disk-read-failed.v1",
        max_groups_per_class=10,
        interval_seconds=900,
    )

    with _working_in(real / FOLDER):
        classes = reader.read_classes(row, settings)

    (lab_run,) = [c for c in classes if c.class_name == "lab_run"]
    assert lab_run.groups[0].held_copies == 1


def test_the_folders_are_split_into_slices_and_each_is_reached(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    names = tuple(f"rlane-done-{index:06x}" for index in range(12))
    for name in names:
        (root / name / "empty").mkdir(parents=True)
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
    reading = ModelDiskClassReading(
        class_name="lab_run",
        status="read",
        root_path=str(root),
        total_bytes=SIZE * len(names),
        entry_count=len(names),
        revision_count=len(names),
        groups=tuple(
            ModelDiskGroup(
                package=name,
                revision="",
                copies=1,
                bytes=SIZE,
                newest_use_age_seconds=1,
                oldest_use_age_seconds=1,
                held_copies=0,
                owners=(),
            )
            for name in names
        ),
    )
    settings = _settings().model_copy(update={"folder_slices": 3})
    reached: list[str] = []
    for turn in range(3):
        handler = HandlerLabDiskWatermark(
            environ={},
            ledger_rows_from=lambda _env: _Rows(),
            now=lambda turn=turn: datetime.fromtimestamp(turn * 300, UTC),
        )
        classes, _, _, _ = handler._read_jobs(
            row, settings, (reading,), interval_seconds=300
        )
        seen = [g.package for g in classes[0].groups if not g.scan_unreached]
        assert 0 < len(seen) < len(names)
        assert all(g.own_work is None for g in classes[0].groups if g.scan_unreached)
        reached.extend(seen)

    assert sorted(reached) == sorted(names)
