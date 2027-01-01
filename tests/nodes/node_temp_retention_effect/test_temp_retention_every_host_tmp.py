# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every host the temp-retention overlay declares ages out its ``/tmp`` (OMN-28167).

Two rows named only the pytest folder under ``/tmp``, so the run folders a lane leaves directly in ``/tmp`` on those
hosts were kept until the system's own default. Each declared ``/tmp`` rule is run as it stands, names and windows
included, with only its path moved under the test's own directory: an idle entry goes, and an entry that a live process
holds, that belongs to another user, or that a lock or protected name marks stays.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    NODE_DIR,
    ProcessReferences,
    load_bounds,
    load_overlay,
    read_process_references,
    run_pass,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention import (
    ModelRetentionPass,
    ModelTempRetentionHost,
    ModelTempRoot,
)

pytestmark = pytest.mark.unit

ROWS = load_overlay(str(NODE_DIR / "overlay.yaml")).hosts
HOST_NAMES = [row.name for row in ROWS]
LOCK_NAMES = ("pass.lock", "pass.lck", "lock")


def _row(name: str) -> ModelTempRetentionHost:
    return next(row for row in ROWS if row.name == name)


def _tmp_root(row: ModelTempRetentionHost) -> ModelTempRoot:
    declared = [root for root in row.temp_roots if root.path == "/tmp"]
    assert len(declared) == 1, (
        f"{row.name} declares {[root.path for root in row.temp_roots]}, not one /tmp root"
    )
    return declared[0]


def _run_declared_tmp_rule(
    row: ModelTempRetentionHost,
    root: Path,
    *,
    references: Callable[[], ProcessReferences | None] = ProcessReferences,
) -> ModelRetentionPass:
    """Run the row's own ``/tmp`` rule over ``root``, at a time one hour past the long window."""
    moved = _tmp_root(row).model_copy(update={"path": str(root)})
    return run_pass(
        row.model_copy(update={"temp_roots": (moved,), "store_ceilings": ()}),
        load_bounds(),
        now=time.time() + (row.windows.retain_hours + 1) * 3600,
        uid=os.getuid(),
        references=references,
        used_percent=lambda _path: 0.0,
    )


def _entry(root: Path, name: str) -> Path:
    folder = root / name
    (folder / "inner").mkdir(parents=True)
    (folder / "inner" / "file").write_text("x", encoding="utf-8")
    return folder


def _fake_root(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "host" / "tmp"
    root.mkdir(parents=True)
    return root


@pytest.mark.parametrize("name", HOST_NAMES)
def test_temp_retention_every_host_tmp_is_declared(name: str) -> None:
    _tmp_root(_row(name))


@pytest.mark.parametrize("name", HOST_NAMES)
def test_temp_retention_every_host_tmp_carries_the_same_names(name: str) -> None:
    declared = _tmp_root(_row(name))
    assert declared.protected_name_patterns == ("claude-[0-9]+",)
    assert declared.lock_name_patterns == (r".*\.lock", r".*\.lck", "lock")


@pytest.mark.parametrize("name", HOST_NAMES)
def test_temp_retention_every_host_tmp_removes_an_idle_entry_and_keeps_marked_names(
    name: str, tmp_path: Path
) -> None:
    root = _fake_root(tmp_path)
    idle = _entry(root, "rdr3-idle")
    session = _entry(root, "claude-1000")
    for lock in LOCK_NAMES:
        (root / lock).write_text("", encoding="utf-8")

    result = _run_declared_tmp_rule(_row(name), root)

    assert not result.errors
    assert result.removed == (str(idle),)
    assert not idle.exists()
    assert sorted(item.name for item in root.iterdir()) == sorted(
        (session.name, *LOCK_NAMES)
    )


@contextmanager
def _process_working_in(folder: Path) -> Iterator[None]:
    holder = subprocess.Popen(
        [sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"],
        cwd=folder,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "up"
        yield
    finally:
        holder.kill()
        holder.wait()


@pytest.mark.skipif(
    not Path("/proc/self").is_dir(), reason="the node reads the Linux process table"
)
@pytest.mark.parametrize("name", HOST_NAMES)
def test_temp_retention_every_host_tmp_keeps_an_entry_in_use(
    name: str, tmp_path: Path
) -> None:
    """The real process read: an entry a live process works in stays, its idle neighbour goes."""
    root = _fake_root(tmp_path)
    idle = _entry(root, "tmp.idle")
    in_use = _entry(root, "tmp.in-use")

    with _process_working_in(in_use):
        result = _run_declared_tmp_rule(
            _row(name), root, references=read_process_references
        )

    assert not result.errors
    assert result.removed == (str(idle),)
    assert result.busy == (str(in_use),)
    assert (in_use / "inner" / "file").is_file()


@pytest.mark.parametrize("name", HOST_NAMES)
def test_temp_retention_every_host_tmp_keeps_another_users_entry(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test cannot give a file away without root, so the owner the node reads is replaced for one entry."""
    root = _fake_root(tmp_path)
    idle = _entry(root, "tmp.mine")
    foreign = _entry(root, "tmp.theirs")
    real_lstat = Path.lstat

    def lstat(path: Path) -> object:
        info = real_lstat(path)
        if path == foreign:
            return SimpleNamespace(st_uid=os.getuid() + 1, st_mode=info.st_mode)
        return info

    monkeypatch.setattr(Path, "lstat", lstat)
    result = _run_declared_tmp_rule(_row(name), root)
    monkeypatch.undo()

    assert not result.errors
    assert result.removed == (str(idle),)
    assert result.kept_count == 1
    assert (foreign / "inner" / "file").is_file()


def test_temp_retention_every_host_tmp_reaches_the_pytest_folder_of_a_lab_run_temp_dir() -> (
    None
):
    """The pytest folder below a lab run temp directory changes with every run, so it is a root of its own."""
    declaring = [
        row
        for row in ROWS
        if any(root.path == "/data/lab-run/runs/.tmp" for root in row.temp_roots)
    ]
    assert declaring, "no row declares the lab run temp directory"
    for row in declaring:
        paths = [Path(root.path) for root in row.temp_roots]
        assert any(
            path.parent == Path("/data/lab-run/runs/.tmp")
            and path.name.startswith("pytest-of-")
            for path in paths
        ), f"{row.name} declares no pytest folder below its lab run temp directory"
