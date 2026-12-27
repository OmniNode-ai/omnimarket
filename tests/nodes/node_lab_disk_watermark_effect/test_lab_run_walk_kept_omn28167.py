# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The walk of a finished lab_run folder is kept, so a run does not read every old folder's metadata again (OMN-28167)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from omnimarket.models.model_host_disk_reading import ModelDiskClassReading
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import host_disk_classes
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    load_schedule,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkOverlay,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.watermark_schedule import (
    render_units,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_disk_inputs import NOW, fake_docker, make_host, overlay_document

pytestmark = pytest.mark.unit


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real_walk = host_disk_classes.walk_entry

    def counting_walk(
        path: Path, spent: Callable[[], bool] | None = None
    ) -> host_disk_classes._Walk:
        walked = real_walk(path, spent)
        seen.append(path.name)
        return walked

    monkeypatch.setattr(host_disk_classes, "walk_entry", counting_walk)
    return seen


def _lab_run(
    tmp_path: Path,
    paths: dict[str, Path],
    *,
    refs: ProcessReferences | None,
    persist: bool = True,
) -> ModelDiskClassReading:
    overlay = ModelLabDiskWatermarkOverlay.model_validate(overlay_document(paths))
    assert overlay.reading is not None
    reader = HostDiskClassReader(
        now=NOW.timestamp,
        process_references=lambda: refs,
        run_docker=fake_docker,
    )
    classes = reader.read_classes(
        overlay.hosts[0],
        overlay.reading,
        entry_cache_file=tmp_path / "state" / "walks.json",
        persist_entry_cache=persist,
    )
    return next(c for c in classes if c.class_name == "lab_run")


def _no_refs() -> ProcessReferences:
    return ProcessReferences(directories=[], blobs=[], commands=[])


def test_a_finished_run_folder_is_walked_once_and_reads_the_same_size(
    tmp_path: Path, walks: list[str]
) -> None:
    paths = make_host(tmp_path)
    first = _lab_run(tmp_path, paths, refs=_no_refs())
    second = _lab_run(tmp_path, paths, refs=_no_refs())
    assert walks.count("run-a") == 1
    assert second.status == "read"
    assert second.total_bytes == first.total_bytes
    assert walks.count("OMN-1") == 2, "worktrees are walked on every run"


@pytest.mark.parametrize("child", ["new-at-the-top", "venv/new-inside-a-child"])
def test_a_run_folder_that_gains_a_file_is_walked_again(
    tmp_path: Path, walks: list[str], child: str
) -> None:
    paths = make_host(tmp_path)
    (paths["lab_run"] / "run-a" / "venv").mkdir()
    first = _lab_run(tmp_path, paths, refs=_no_refs())
    (paths["lab_run"] / "run-a" / child).write_bytes(b"w" * 65536)
    second = _lab_run(tmp_path, paths, refs=_no_refs())
    assert walks.count("run-a") == 2
    assert second.total_bytes > first.total_bytes


def test_a_held_run_folder_is_walked_on_every_run(
    tmp_path: Path, walks: list[str]
) -> None:
    paths = make_host(tmp_path)
    held = ProcessReferences(
        directories=[paths["lab_run"] / "run-a"], blobs=[], commands=[]
    )
    _lab_run(tmp_path, paths, refs=_no_refs())
    _lab_run(tmp_path, paths, refs=held)
    _lab_run(tmp_path, paths, refs=_no_refs())
    assert walks.count("run-a") == 3


def test_nothing_is_kept_while_the_process_references_cannot_be_read(
    tmp_path: Path, walks: list[str]
) -> None:
    paths = make_host(tmp_path)
    _lab_run(tmp_path, paths, refs=None)
    _lab_run(tmp_path, paths, refs=None)
    assert walks.count("run-a") == 2


def test_a_dry_run_keeps_no_walk(tmp_path: Path, walks: list[str]) -> None:
    paths = make_host(tmp_path)
    _lab_run(tmp_path, paths, refs=_no_refs(), persist=False)
    _lab_run(tmp_path, paths, refs=_no_refs())
    assert walks.count("run-a") == 2


def test_the_unit_reads_at_the_idle_io_class(tmp_path: Path) -> None:
    service, _timer = render_units(
        load_schedule(),
        "pool-a",
        python=Path("/srv/venv/bin/python"),
        source_root=Path("/srv/omnimarket"),
        overlay_file=Path("/srv/overlay.yaml"),
        home=tmp_path,
        workspace_root=Path("/srv/workspace"),
        workspace_config_root=Path("/srv/config"),
    )
    assert "\nIOSchedulingClass=idle\n" in service
