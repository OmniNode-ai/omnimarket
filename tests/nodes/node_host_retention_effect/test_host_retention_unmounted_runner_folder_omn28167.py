# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Report-only unmounted runner folder naming."""

from __future__ import annotations

import os
from pathlib import Path

from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    FakeRunnerRemove,
    FakeSuperseded,
    entry,
    make_ports,
    run,
)


def _plant(tmp_path: Path):
    root = tmp_path / "runners"
    root.mkdir()
    old = entry(root, "old-runner", days=10)
    live = entry(root, "live-runner", days=10)
    (root / "plain.txt").write_text("x")
    os.symlink(live, root / "link-runner")
    return root, old, live


def _fields(root: Path):
    return {"runner_roots": [str(root)]}


def test_unmounted_runner_folder_names_only_unmounted_and_removes_nothing(tmp_path):
    root, old, live = _plant(tmp_path)
    remove = FakeRunnerRemove()
    ports = make_ports(
        runner_remove=remove,
        superseded=FakeSuperseded(mounts={str(live / "work")}),
    )
    result = run(tmp_path, _fields(root), ports=ports)
    assert [f.path for f in result.unmounted_runner_folders] == [str(old)]
    assert result.unmounted_runner_folders[0].bytes > 0
    assert result.unmounted_runner_folders[0].last_write
    assert old.is_dir()
    assert live.is_dir()
    assert (old / "f0").exists()
    assert (live / "f0").exists()
    assert remove.calls == []


def test_unmounted_runner_folder_runner_work_class_only(tmp_path):
    root, old, live = _plant(tmp_path)
    ports = make_ports(superseded=FakeSuperseded(mounts={str(live)}))
    result = run(tmp_path, _fields(root), ports=ports, classes=("runner_work",))
    assert [f.path for f in result.unmounted_runner_folders] == [str(old)]
    result = run(tmp_path, _fields(root), ports=ports, classes=("uv_cache",))
    assert result.unmounted_runner_folders == ()


def test_unmounted_runner_folder_mounts_unreadable(tmp_path):
    root, _old, _live = _plant(tmp_path)
    ports = make_ports(superseded=FakeSuperseded(mounts=None))
    result = run(tmp_path, _fields(root), ports=ports)
    assert result.unmounted_runner_folders == ()
    assert any("runner roots: container mounts unreadable" in e for e in result.errors)


def test_unmounted_runner_folder_missing_root_is_absent(tmp_path):
    missing = tmp_path / "nope"
    result = run(tmp_path, _fields(missing), ports=make_ports())
    assert str(missing) in result.absent
    assert result.status == "ok"


def test_unmounted_runner_folder_is_logged_with_host_size_and_last_write(
    tmp_path, caplog
):
    root, old, live = _plant(tmp_path)
    ports = make_ports(superseded=FakeSuperseded(mounts={str(live)}))
    result = run(tmp_path, _fields(root), ports=ports, dry_run=True)
    folder = result.unmounted_runner_folders[0]
    assert caplog.messages == [
        f"unmounted runner folder host=pool-a path={old} "
        f"bytes={folder.bytes} last_write={folder.last_write}"
    ]
