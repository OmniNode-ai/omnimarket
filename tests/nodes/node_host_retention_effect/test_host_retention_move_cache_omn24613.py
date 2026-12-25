# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cache folder on the root disk is moved to the declared volume and a symlink left at its old path (OMN-24613)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
    load_bounds,
    validate_declarations,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionOverlay,
    ModelHostRetentionRequest,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_retention_fakes import (
    NOW,
    UID,
    FakeMounts,
    FakeSuperseded,
    make_ports,
    overlay_file,
    run,
)


def _cache(path: Path) -> Path:
    (path / "sub").mkdir(parents=True)
    (path / "sub" / "blob").write_bytes(b"x" * 8192)
    (path / "link").symlink_to("sub/blob")
    return path


def _paths(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "nvme" / "home-cache").mkdir(parents=True)
    return tmp_path / "root" / "home" / ".npm", tmp_path / "nvme/home-cache/npm"


def _hosts(path: Path, target: Path, **fields: Any) -> dict[str, Any]:
    row = {"name": "npm-cache", "path": str(path), "move_to": str(target), **fields}
    return {"superseded_caches": [row]}


@pytest.mark.parametrize("leaf", [".npm", "ms-playwright", "node"])
def test_move_cache_lands_on_the_target_and_the_old_path_still_reads(
    tmp_path: Path, leaf: str
) -> None:
    (tmp_path / "nvme" / "home-cache").mkdir(parents=True)
    old = _cache(tmp_path / "root" / "home" / leaf)
    target = tmp_path / "nvme" / "home-cache" / leaf
    result = run(tmp_path, _hosts(old, target))
    assert result.status == "ok", result.refusals
    assert not result.errors
    assert [(i.path, i.action) for i in result.items] == [(str(old), "move")]
    assert old.is_symlink()
    assert old.resolve() == target
    assert (old / "sub" / "blob").read_bytes() == b"x" * 8192
    assert (target / "link").is_symlink()
    assert sorted(p.name for p in old.parent.iterdir()) == [leaf]
    assert sorted(p.name for p in target.parent.iterdir()) == [leaf]


def test_move_cache_a_second_pass_reads_already_moved(tmp_path: Path) -> None:
    old, target = _paths(tmp_path)
    _cache(old)
    run(tmp_path, _hosts(old, target))
    again = run(tmp_path, _hosts(old, target))
    assert again.status == "ok", again.refusals
    assert not again.items
    assert [k.reason for k in again.kept] == ["already_moved"]
    assert old.resolve() == target


def test_move_cache_dry_run_lists_and_moves_nothing(tmp_path: Path) -> None:
    old, target = _paths(tmp_path)
    _cache(old)
    result = run(tmp_path, _hosts(old, target), dry_run=True)
    assert [i.action for i in result.items] == ["move"]
    assert not old.is_symlink()
    assert not target.exists()


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("held", "held_by_process"),
        ("mounted", "mounted_by_container"),
        ("target_exists", "target_exists"),
        ("target_absent", "target_absent"),
    ],
)
def test_move_cache_stays_when_a_guard_holds_it(
    tmp_path: Path, setup: str, reason: str
) -> None:
    old, target = _paths(tmp_path)
    _cache(old)
    refs: Any = None
    ports = None
    if setup == "held":
        refs = ProcessReferences(blobs=[f"npm --cache {old}/x"])
    if setup == "mounted":
        ports = make_ports(
            mounts=FakeMounts(set()), superseded=FakeSuperseded(mounts={str(old)})
        )
    if setup == "target_exists":
        _cache(target)
    if setup == "target_absent":
        target.parent.rmdir()
    result = run(tmp_path, _hosts(old, target), refs=refs, ports=ports)
    assert [k.reason for k in result.kept] == [reason]
    assert old.is_dir()
    assert not old.is_symlink()


@pytest.mark.parametrize(
    "fields",
    [{"remove": True}, {"ids": ["1"]}],
)
def test_move_cache_row_that_also_deletes_or_fans_out_is_refused(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    old, target = _paths(tmp_path)
    _cache(old)
    result = run(tmp_path, _hosts(old, target, **fields))
    assert result.status == "refused"
    assert old.is_dir()
    assert not old.is_symlink()


@pytest.mark.parametrize("target_leaf", ["documents", "npm/../npm"])
def test_move_cache_to_a_folder_the_contract_does_not_allow_is_refused(
    tmp_path: Path, target_leaf: str
) -> None:
    old, target = _paths(tmp_path)
    _cache(old)
    result = run(tmp_path, _hosts(old, Path(f"{target.parent}/{target_leaf}")))
    assert result.status == "refused"
    assert old.is_dir()
    assert not old.is_symlink()


def test_move_cache_a_process_that_appears_during_the_copy_stops_the_swap(
    tmp_path: Path,
) -> None:
    old, target = _paths(tmp_path)
    _cache(old)
    reads = iter(
        [ProcessReferences(), ProcessReferences(blobs=[f"npm --cache {old}/x"])]
    )
    handler = HandlerHostRetention(
        now=lambda: NOW, references=lambda: next(reads), ports=make_ports(), uid=UID
    )
    result = handler.handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **_hosts(old, target)),
        )
    )
    assert [k.reason for k in result.kept] == ["held_by_process"]
    assert old.is_dir()
    assert not old.is_symlink()
    assert list(target.parent.iterdir()) == []


def test_move_cache_example_overlay_declares_the_three_root_disk_caches(
    monkeypatch: pytest.MonkeyPatch, declared_paths_as_written: None
) -> None:
    # The home a ~/ row expands to is pinned outside every root the row declares, whatever this host's temp folder is.
    monkeypatch.setenv("HOME", "/srv/pool-user/login")
    example = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_host_retention_effect/overlay.example.yaml"
    )
    overlay = ModelHostRetentionOverlay.model_validate(
        yaml.safe_load(example.read_text())
    )
    moves = [
        (row, cache)
        for row in overlay.hosts
        for cache in row.superseded_caches
        if cache.move_to is not None
    ]
    assert sorted(Path(cache.path).name for _, cache in moves) == [
        ".npm",
        "ms-playwright",
        "node",
    ]
    assert not validate_declarations(
        moves[0][0], load_bounds(), classes=("superseded_cache",)
    )
