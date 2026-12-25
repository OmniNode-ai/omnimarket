# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Folders of a superseded cache layout are listed, and removed once nothing mounts or holds them (OMN-28172)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import host_retention_ports
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    _CLASS_BUDGET_SECONDS,
    _DEFAULT_CLASSES,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_retention_fakes import (
    UID,
    FakeMounts,
    FakeSuperseded,
    FakeUnits,
    make_ports,
    run,
)


def _folder(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "blob").write_bytes(b"x" * 8192)
    return path


def _row(path: Path, **fields: Any) -> dict[str, Any]:
    return {"name": "old-layout", "path": str(path), "remove": True, **fields}


def _hosts(*rows: dict[str, Any], **other: Any) -> dict[str, Any]:
    return {"superseded_caches": list(rows), **other}


def test_superseded_cache_folder_runner_and_package_cache_are_listed_and_removed(
    tmp_path: Path,
) -> None:
    runners = [_folder(tmp_path / "old" / "runners" / i / "npm") for i in ("1", "2")]
    package = _folder(tmp_path / "old" / "home" / "uv-cache")
    result = run(
        tmp_path,
        _hosts(
            _row(tmp_path / "old/runners/{id}/npm", ids=["1", "2"]),
            _row(package, name="old-uv"),
        ),
    )
    assert result.status == "ok", result.refusals
    assert sorted(i.path for i in result.items) == sorted(
        str(p) for p in [*runners, package]
    )
    assert all(i.class_name == "superseded_cache" for i in result.items)
    assert not any(p.exists() for p in [*runners, package])
    (totals,) = result.totals
    assert totals.removed_count == 3
    assert totals.freed_bytes >= 3 * 8192


def test_superseded_cache_folder_dry_run_lists_and_removes_nothing(
    tmp_path: Path,
) -> None:
    old = _folder(tmp_path / "old" / "a" / "uv-cache")
    result = run(tmp_path, _hosts(_row(old)), dry_run=True)
    assert [i.path for i in result.items] == [str(old)]
    assert old.exists()


def test_superseded_cache_folder_row_is_listing_only_until_it_says_remove(
    tmp_path: Path,
) -> None:
    old = _folder(tmp_path / "old" / "a" / "uv-cache")
    result = run(tmp_path, _hosts({"name": "old-layout", "path": str(old)}))
    assert [(i.path, i.action) for i in result.items] == [(str(old), "list")]
    assert old.exists()


@pytest.mark.parametrize("mounted", ["", "/inner", "/.."])
def test_superseded_cache_folder_mounted_by_a_container_is_kept(
    tmp_path: Path, mounted: str
) -> None:
    old = _folder(tmp_path / "old" / "a" / "uv-cache")
    source = str(old.parent) if mounted == "/.." else str(old) + mounted
    result = run(
        tmp_path,
        _hosts(_row(old)),
        ports=make_ports(superseded=FakeSuperseded(mounts={source, "/"})),
    )
    assert old.exists()
    assert [k.reason for k in result.kept] == ["mounted_by_container"]


def test_superseded_cache_folder_a_root_mount_alone_does_not_hold_it(
    tmp_path: Path,
) -> None:
    old = _folder(tmp_path / "old" / "a" / "uv-cache")
    run(
        tmp_path,
        _hosts(_row(old)),
        ports=make_ports(superseded=FakeSuperseded(mounts={"/"})),
    )
    assert not old.exists()


@pytest.mark.parametrize("how", ["cwd", "cmdline"])
def test_superseded_cache_folder_held_by_a_process_is_kept(
    tmp_path: Path, how: str
) -> None:
    old = _folder(tmp_path / "old" / "a" / "uv-cache")
    refs = (
        ProcessReferences(directories=[old / "deeper"])
        if how == "cwd"
        else ProcessReferences(blobs=[f"tool --cache-dir {old}/x"])
    )
    result = run(tmp_path, _hosts(_row(old)), refs=refs)
    assert old.exists()
    assert [k.reason for k in result.kept] == ["held_by_process"]


def test_superseded_cache_folder_named_by_a_unit_file_is_kept(tmp_path: Path) -> None:
    old = _folder(tmp_path / "old" / "a" / "uv-cache")
    result = run(
        tmp_path,
        _hosts(_row(old)),
        ports=make_ports(units=FakeUnits([f"Environment=UV_CACHE_DIR={old}\n"])),
    )
    assert old.exists()
    assert [k.reason for k in result.kept] == ["referenced_by_unit"]


def test_superseded_cache_folder_stays_when_the_mounts_cannot_be_read(
    tmp_path: Path,
) -> None:
    old = _folder(tmp_path / "old" / "a" / "uv-cache")
    result = run(
        tmp_path,
        _hosts(_row(old)),
        ports=make_ports(
            mounts=FakeMounts(set()), superseded=FakeSuperseded(mounts=None)
        ),
    )
    assert old.exists()
    assert "superseded_cache: container mounts unreadable" in result.errors


def test_superseded_cache_folder_gone_already_is_not_an_error(tmp_path: Path) -> None:
    result = run(tmp_path, _hosts(_row(tmp_path / "old/a/uv-cache")))
    assert result.status == "ok"
    assert result.errors == ()
    assert [k.reason for k in result.kept] == ["already_gone"]


@pytest.mark.parametrize("layout", ["same", "inside", "parent"])
def test_superseded_cache_folder_row_naming_a_live_path_is_refused(
    tmp_path: Path, layout: str
) -> None:
    live = _folder(tmp_path / "new" / "uv" / "uv-cache")
    named = {
        "same": live,
        "inside": _folder(live / "pip"),
        "parent": live.parent,
    }[layout]
    result = run(
        tmp_path,
        _hosts(
            _row(named),
            uv_caches=[
                {
                    "path": str(live),
                    "uv_binary": "uv",
                    "min_gib": 1,
                    "timeout_seconds": 5,
                }
            ],
        ),
        classes=("superseded_cache",),
    )
    assert result.status == "refused"
    assert live.exists()


@pytest.mark.parametrize("name", ["documents", "memory", ".git"])
def test_superseded_cache_folder_of_an_unlisted_name_is_refused(
    tmp_path: Path, name: str
) -> None:
    other = _folder(tmp_path / "old" / "a" / name)
    result = run(tmp_path, _hosts(_row(other)))
    assert result.status == "refused"
    assert other.exists()


def test_superseded_cache_folder_of_another_user_is_emptied_as_that_user(
    tmp_path: Path,
) -> None:
    old = _folder(tmp_path / "old" / "a" / "npm")
    superseded = FakeSuperseded()
    result = run(
        tmp_path,
        _hosts(_row(old, remover_image="runner-image:1")),
        ports=make_ports(superseded=superseded),
        uid=UID + 1,
    )
    assert superseded.emptied == [(str(old), UID, "runner-image:1")]
    assert not (old / "blob").exists()
    assert result.totals[0].removed_count == 1


def test_superseded_cache_folder_of_another_user_without_an_image_is_listed_and_left(
    tmp_path: Path,
) -> None:
    old = _folder(tmp_path / "old" / "a" / "npm")
    result = run(tmp_path, _hosts(_row(old)), uid=UID + 1)
    assert old.exists()
    assert [k.reason for k in result.kept] == ["not_removable"]


@pytest.mark.parametrize("seen", [True, None])
def test_superseded_cache_folder_of_another_user_with_a_host_process_of_that_user(
    tmp_path: Path, seen: bool | None
) -> None:
    old = _folder(tmp_path / "old" / "a" / "npm")
    superseded = FakeSuperseded(holder=seen)
    result = run(
        tmp_path,
        _hosts(_row(old, remover_image="runner-image:1")),
        ports=make_ports(superseded=superseded),
        uid=UID + 1,
    )
    assert superseded.emptied == []
    assert [k.reason for k in result.kept] == ["held_by_process"]


def test_superseded_cache_folder_mounts_are_read_from_stopped_containers_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        out = "c1\n" if argv[1] == "ps" else "/old/uv-cache\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(host_retention_ports, "_run", fake_run)
    sources = host_retention_ports.DockerSupersededFolders(5).mount_sources()
    assert sources == {"/old/uv-cache"}
    assert calls[0] == ["docker", "ps", "-aq"]


def test_superseded_cache_folder_emptying_runs_as_the_owner_and_never_as_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(host_retention_ports, "_run", fake_run)
    port = host_retention_ports.DockerSupersededFolders(5)
    port.empty_as("/old/npm", 1001, 1001, "image:1", 5)
    (argv,) = calls
    assert argv[argv.index("--user") + 1] == "1001:1001"
    assert "type=bind,src=/old/npm,dst=/superseded" in argv
    assert argv[-5:] == ["/superseded", "-xdev", "-mindepth", "1", "-delete"]
    with pytest.raises(OSError, match="never emptied as root"):
        port.empty_as("/old/npm", 0, 0, "image:1", 5)


@pytest.mark.parametrize(
    ("cgroup", "held"),
    [("0::/system.slice/docker-abc.scope\n", False), ("0::/user.slice\n", True)],
)
def test_superseded_cache_folder_holder_is_a_process_outside_every_container(
    tmp_path: Path, cgroup: str, held: bool
) -> None:
    (tmp_path / "self").mkdir()
    (tmp_path / "42").mkdir()
    (tmp_path / "42" / "cgroup").write_text(cgroup)
    port = host_retention_ports.DockerSupersededFolders(5, proc_root=str(tmp_path))
    assert port.unseen_holder(UID) is held
    assert port.unseen_holder(UID + 1) is False


def test_superseded_cache_folder_class_is_part_of_the_scheduled_tick() -> None:
    assert "superseded_cache" in _DEFAULT_CLASSES
    assert sum(_CLASS_BUDGET_SECONDS.values()) < 3600
