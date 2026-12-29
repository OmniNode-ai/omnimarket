# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_serve_units: the declared step that grows a host's system volume (OMN-28167 AC131).

The wanted size is the host row's ``system_volume_gib``. Every host command goes through a recording runner, so no
volume of the machine running the test is read or changed.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_host_installer_serve_units.models.model_serve_units import (
    ModelServeUnitsRequest,
    ModelServeUnitsResult,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_host_installer_serve_units.test_host_serve_units import Host
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
)

GIB = 1024**3
ROOT_DEVICE = "/dev/mapper/sys--vg-root--lv"
ROOT_VOLUME = "/dev/sys-vg/root-lv"


class VolumeHost(Host):
    """A pool host whose system volume and volume group are a small model the recording runner reads and changes."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        wanted_gib: int | None = 250,
        size_gib: int = 100,
        free_gib: int = 255,
        filesystem: str = "ext4",
        filesystem_gib: int | None = None,
    ) -> None:
        super().__init__(tmp_path)
        self.wanted_gib = wanted_gib
        self.size = size_gib * GIB
        self.free = free_gib * GIB
        self.filesystem = filesystem
        self.filesystem_size = (
            size_gib if filesystem_gib is None else filesystem_gib
        ) * GIB
        self.machine_name = "pool-a"
        self.hostnames: tuple[str, ...] = ()
        # Planted faults: a command that exits non-zero, an extend that reports success and changes nothing.
        self.failing: str | None = None
        self.extend_does_nothing = False
        self.logical = True

    def run(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        unset: Sequence[str] = (),
    ) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.commands.append(argv)
        command = argv[2:] if argv[:2] == ["sudo", "-n"] else argv
        name = command[0]
        if name == self.failing:
            return subprocess.CompletedProcess(argv, 5, "", f"{name}: planted failure")
        if name == "findmnt":
            mount = {
                "source": ROOT_DEVICE,
                "fstype": self.filesystem,
                "size": self.filesystem_size,
            }
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"filesystems": [mount]}), ""
            )
        if name == "lvs":
            assert command[-1] == ROOT_DEVICE
            if not self.logical:
                return subprocess.CompletedProcess(argv, 5, "", "not a logical volume")
            volume = {
                "vg_name": "sys-vg",
                "lv_path": ROOT_VOLUME,
                "lv_size": str(self.size),
                "vg_free": str(self.free),
            }
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"report": [{"lv": [volume]}]}), ""
            )
        if name == "lvextend":
            wanted = int(command[command.index("--size") + 1].removesuffix("b"))
            if not self.extend_does_nothing:
                self.free -= wanted - self.size
                self.size = wanted
            return subprocess.CompletedProcess(argv, 0, "resized\n", "")
        if name in ("resize2fs", "xfs_growfs"):
            self.filesystem_size = self.size
            return subprocess.CompletedProcess(argv, 0, "grown\n", "")
        raise AssertionError(f"unexpected command {argv}")

    def table(
        self, *, local: bool = False, bus_lane: str | None = "test-lane"
    ) -> ModelLabHostsTable:
        row: dict[str, Any] = {
            "name": "pool-a",
            "target": "pool-a",
            "local": local,
            "hostnames": list(self.hostnames),
        }
        if self.wanted_gib is not None:
            row["system_volume_gib"] = self.wanted_gib
        return ModelLabHostsTable.model_validate({"hosts": [row], "bus_lane": bus_lane})

    def grow(
        self, mode: str = "install", *, uid: int = 1000, **kw: Any
    ) -> ModelServeUnitsResult:
        handler = self.handler(uid=lambda: uid, machine=lambda: self.machine_name)
        return handler.handle(
            ModelServeUnitsRequest(
                unit="system-volume", mode=mode, host_name="pool-a", **kw
            )
        )

    @property
    def writes(self) -> list[list[str]]:
        """The commands that change a volume or a filesystem, without their privilege prefix."""
        stripped = [a[2:] if a[:2] == ["sudo", "-n"] else a for a in self.commands]
        return [a for a in stripped if a[0] not in ("findmnt", "lvs")]


def test_dry_run_prints_both_numbers_and_writes_nothing(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path)
    result = host.grow("dry-run")
    assert result.status == "success", result.stderr
    assert "current 100.00 GiB" in result.stdout
    assert "wanted 250.00 GiB" in result.stdout
    assert result.system_volume is not None
    assert result.system_volume.current_bytes == 100 * GIB
    assert result.system_volume.wanted_bytes == 250 * GIB
    assert result.changed is True
    assert host.writes == []


def test_install_grows_the_system_volume_online_and_reads_the_size_back(
    tmp_path: Path,
) -> None:
    host = VolumeHost(tmp_path)
    result = host.grow()
    assert result.status == "success", result.stderr
    assert host.writes == [
        ["lvextend", "--size", f"{250 * GIB}b", ROOT_VOLUME],
        ["resize2fs", ROOT_VOLUME],
    ]
    assert result.changed is True
    assert result.system_volume is not None
    assert result.system_volume.current_bytes == 250 * GIB
    assert result.system_volume.filesystem_bytes == 250 * GIB
    assert result.system_volume.volume_group_free_bytes == 105 * GIB
    assert "read back 250.00 GiB" in result.stdout


def test_an_xfs_system_volume_grows_at_its_mount_point(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path, filesystem="xfs")
    result = host.grow()
    assert result.status == "success", result.stderr
    assert host.writes[-1] == ["xfs_growfs", "/"]


@pytest.mark.parametrize("mode", ["dry-run", "install"])
def test_a_planted_wrong_host_is_refused(tmp_path: Path, mode: str) -> None:
    host = VolumeHost(tmp_path)
    host.machine_name = "pool-b"
    result = host.grow(mode)
    assert result.status == "refused"
    assert result.reason == "wrong-host"
    assert "pool-b" in result.stderr
    assert host.commands == []


def test_a_native_host_name_the_row_declares_is_the_stated_host(
    tmp_path: Path,
) -> None:
    host = VolumeHost(tmp_path)
    host.machine_name = "pool-a-native"
    host.hostnames = ("pool-a-native",)
    assert host.grow().status == "success"


@pytest.mark.parametrize("mode", ["dry-run", "install"])
def test_a_planted_smaller_size_is_refused(tmp_path: Path, mode: str) -> None:
    host = VolumeHost(tmp_path, wanted_gib=80)
    result = host.grow(mode)
    assert result.status == "refused"
    assert result.reason == "system-volume-would-shrink"
    assert "100.00 GiB" in result.stderr
    assert "80.00 GiB" in result.stderr
    assert host.writes == []


@pytest.mark.parametrize("mode", ["dry-run", "install"])
def test_too_little_free_room_in_the_volume_group_is_refused(
    tmp_path: Path, mode: str
) -> None:
    host = VolumeHost(tmp_path, free_gib=149)
    result = host.grow(mode)
    assert result.status == "refused"
    assert result.reason == "volume-group-free-too-small"
    assert "149.00 GiB" in result.stderr
    assert host.writes == []


def test_free_room_that_is_exactly_the_growth_is_enough(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path, free_gib=150)
    assert host.grow().status == "success"


def test_a_filesystem_that_does_not_grow_online_is_refused(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path, filesystem="btrfs")
    result = host.grow()
    assert result.status == "refused"
    assert result.reason == "filesystem-does-not-grow-online"
    assert "btrfs" in result.stderr
    assert host.writes == []


def test_a_system_volume_that_is_not_a_logical_volume_is_refused(
    tmp_path: Path,
) -> None:
    host = VolumeHost(tmp_path)
    host.logical = False
    result = host.grow()
    assert result.status == "refused"
    assert result.reason == "system-volume-unreadable"
    assert host.writes == []


def test_a_row_without_a_wanted_size_is_refused(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path, wanted_gib=None)
    result = host.grow()
    assert result.status == "refused"
    assert result.reason == "no-system-volume-size"
    assert host.commands == []


def test_a_volume_already_at_the_wanted_size_is_not_extended(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path, wanted_gib=100)
    result = host.grow()
    assert result.status == "success", result.stderr
    assert result.changed is False
    assert "no change" in result.stdout
    assert [a[0] for a in host.writes] == ["resize2fs"]


def test_a_second_install_finishes_a_filesystem_an_earlier_one_left_small(
    tmp_path: Path,
) -> None:
    host = VolumeHost(tmp_path, size_gib=250, free_gib=105, filesystem_gib=100)
    result = host.grow()
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert result.system_volume is not None
    assert result.system_volume.filesystem_bytes == 250 * GIB
    assert "lvextend" not in [a[0] for a in host.writes]


def test_a_size_that_does_not_read_back_is_a_failure(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path)
    host.extend_does_nothing = True
    result = host.grow()
    assert result.status == "failure"
    assert "read back" in result.stderr


@pytest.mark.parametrize("command", ["lvextend", "resize2fs"])
def test_a_command_that_fails_is_a_failure(tmp_path: Path, command: str) -> None:
    host = VolumeHost(tmp_path)
    host.failing = command
    result = host.grow()
    assert result.status == "failure"
    assert result.exit_code == 5
    assert "planted failure" in result.stderr


def test_the_step_never_restarts_shrinks_or_touches_another_volume(
    tmp_path: Path,
) -> None:
    host = VolumeHost(tmp_path)
    for mode in ("dry-run", "install", "status", "uninstall"):
        host.grow(mode)
    assert {a[0] for a in host.writes} == {"lvextend", "resize2fs"}
    assert all(a[-1] == ROOT_VOLUME for a in host.writes)


def test_uninstall_is_refused_because_it_would_shrink(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path)
    result = host.grow("uninstall")
    assert result.status == "refused"
    assert result.reason == "system-volume-never-shrinks"
    assert host.commands == []


@pytest.mark.parametrize(("uid", "prefix"), [(0, []), (1000, ["sudo", "-n"])])
def test_volume_commands_are_privileged_only_when_the_caller_is_not_root(
    tmp_path: Path, uid: int, prefix: list[str]
) -> None:
    host = VolumeHost(tmp_path)
    assert host.grow(uid=uid).status == "success"
    extend = next(a for a in host.commands if "lvextend" in a)
    assert extend[: extend.index("lvextend")] == prefix


def test_a_launchd_host_is_refused(tmp_path: Path) -> None:
    host = VolumeHost(tmp_path)
    result = host.grow(platform="launchd")
    assert result.status == "refused"
    assert result.reason == "system-volume-linux-only"
    assert host.commands == []


def test_the_serve_unit_request_still_requires_its_roots() -> None:
    with pytest.raises(ValidationError):
        ModelServeUnitsRequest(host_name="pool-a")


def test_a_wanted_size_below_one_is_refused_by_the_host_row() -> None:
    with pytest.raises(ValidationError):
        ModelLabHostsTable.model_validate(
            {"hosts": [{"name": "a", "target": "a", "system_volume_gib": 0}]}
        )


async def test_the_settings_command_sets_the_wanted_size_on_that_hosts_row_only() -> (
    None
):
    document: dict[str, Any] = {
        "registry_root_candidates": ["/srv/lab/registry"],
        "hosts": [
            {"name": "pool-a", "target": "pool-a"},
            {"name": "pool-b", "target": "pool-b"},
        ],
    }
    record = ModelOverlayStoreRecord(
        overlay_id="lab_hosts",
        digest=document_digest(document),
        document=document,
        source_ref="lab_hosts@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    handler, bus, _ = build({"lab_hosts": record})
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "lab_hosts",
                "key": "hosts.pool-a.system_volume_gib",
                "value": 250,
                "actor": ACTOR,
            }
        )
    )
    stored = [json.loads(value) for _topic, _key, value in bus.published]
    written = next(r for r in stored if r.get("overlay_id") == "lab_hosts")
    rows = {row["name"]: row for row in written["document"]["hosts"]}
    assert rows["pool-a"]["system_volume_gib"] == 250
    assert "system_volume_gib" not in rows["pool-b"]
