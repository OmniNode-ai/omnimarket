# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_serve_units: the uv cache and the lane worktrees sit on one mount (OMN-26371).

uv fills an environment from its cache by hard link, and a hard link does not cross a mount, also between two mounts of
one device. A cache root on another mount than the directory lanes make worktrees in therefore copies every package into
every worktree, so the install is refused.
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_host_installer_serve_units.handlers.handler_serve_units import (
    load_contract,
    mount_point_of,
)
from omnimarket.nodes.node_host_installer_serve_units.models.model_serve_units import (
    ModelServeUnitsResult,
)
from tests.nodes.node_host_installer_serve_units.test_host_serve_units import (
    Host,
)
from tests.nodes.node_host_installer_serve_units.test_host_serve_units_temp_cache_roots import (
    _table_with,
    _volume_at,
)

REASON = "cache-worktree-mount-differs"


def _mount_table(tmp_path: Path, *points: Path | str) -> Path:
    """A mount table in the kernel's format whose mounts all name one device."""
    lines = [
        f"{30 + index} 29 259:1 /sub{index} {point} rw,relatime shared:1 - ext4 /dev/disk rw\n"
        for index, point in enumerate(("/", *points))
    ]
    table = tmp_path / "mountinfo"
    table.write_text("".join(lines), encoding="utf-8")
    return table


def _install(
    tmp_path: Path, host: Host, table: Path, **keys: str
) -> ModelServeUnitsResult:
    return host.handler(
        hosts=_table_with(host, **keys),
        volume=_volume_at(300),
        mount=lambda path: mount_point_of(path, table),
    ).handle(host.request(mode="install"))


def test_cache_worktree_mount_two_mounts_of_one_device_are_refused(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    cache, data = tmp_path / "bound", tmp_path / "nvme"
    result = _install(
        tmp_path,
        host,
        _mount_table(tmp_path, cache, data),
        lab_cache_root=str(cache / ".cache"),
        lab_worktree_root=str(data / "omni_worktrees"),
    )
    assert result.status == "refused", result.stdout
    assert result.reason == REASON
    assert str(cache) in result.stderr
    assert str(data) in result.stderr
    assert not (host.home / ".config").exists()
    assert not (host.root / "omni_worktrees").exists()


def test_cache_worktree_mount_one_mount_is_admitted(tmp_path: Path) -> None:
    host = Host(tmp_path)
    data = tmp_path / "nvme"
    result = _install(
        tmp_path,
        host,
        _mount_table(tmp_path, data),
        lab_cache_root=str(data / ".cache"),
        lab_worktree_root=str(data / "omni_worktrees"),
    )
    assert result.status == "success", result.stderr


def test_cache_worktree_mount_a_mount_at_the_uv_folder_itself_is_refused(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    data = tmp_path / "nvme"
    result = _install(
        tmp_path,
        host,
        _mount_table(tmp_path, data, data / ".cache" / "uv"),
        lab_cache_root=str(data / ".cache"),
        lab_worktree_root=str(data / "omni_worktrees"),
    )
    assert result.reason == REASON


def test_cache_worktree_mount_without_a_declared_worktree_root_reads_the_registry_one(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    data = tmp_path / "nvme"
    result = _install(
        tmp_path,
        host,
        _mount_table(tmp_path, data),
        lab_cache_root=str(data / ".cache"),
    )
    assert result.reason == REASON
    assert str(host.root / "omni_worktrees") in result.stderr


def test_cache_worktree_mount_a_held_registry_directory_is_the_one_compared(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    (host.root / "omni_worktrees" / "OMN-1").mkdir(parents=True)
    data = tmp_path / "nvme"
    result = _install(
        tmp_path,
        host,
        _mount_table(tmp_path, data),
        lab_cache_root=str(data / ".cache"),
        lab_worktree_root=str(data / "omni_worktrees"),
    )
    assert result.reason == REASON


def test_cache_worktree_mount_a_row_without_a_cache_root_is_not_compared(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    data = tmp_path / "nvme"
    result = _install(
        tmp_path,
        host,
        _mount_table(tmp_path, data),
        lab_worktree_root=str(data / "omni_worktrees"),
    )
    assert result.status == "success", result.stderr


def test_cache_worktree_mount_an_unreadable_mount_table_is_refused(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    data = tmp_path / "nvme"
    unreadable = tmp_path / "a-directory"
    unreadable.mkdir()
    result = _install(tmp_path, host, unreadable, lab_cache_root=str(data / ".cache"))
    assert result.status == "refused"
    assert result.reason == "mount-table-unreadable"


def test_cache_worktree_mount_the_longest_whole_component_prefix_wins(
    tmp_path: Path,
) -> None:
    table = _mount_table(tmp_path, "/srv", "/srv/data", "/srv/with\\040space")
    assert mount_point_of(Path("/srv/data/x"), table) == "/srv/data"
    assert mount_point_of(Path("/srv/database"), table) == "/srv"
    assert mount_point_of(Path("/srv/with space/x"), table) == "/srv/with space"
    assert mount_point_of(Path("/elsewhere"), table) == "/"


def test_cache_worktree_mount_a_link_is_followed_to_its_mount(tmp_path: Path) -> None:
    data = tmp_path / "nvme"
    (data / "trees").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(data / "trees")
    table = _mount_table(tmp_path, data)
    assert mount_point_of(link / "new", table) == str(data)


def test_cache_worktree_mount_a_host_without_a_mount_table_walks_to_a_mount(
    tmp_path: Path,
) -> None:
    point = mount_point_of(tmp_path / "not" / "made", tmp_path / "absent")
    assert Path(point).is_mount()
    assert str(tmp_path).startswith(point.rstrip("/") + "/")


def test_cache_worktree_mount_the_table_path_is_declared_in_the_contract() -> None:
    assert load_contract()["unit"]["mount_table"] == "/proc/self/mountinfo"
