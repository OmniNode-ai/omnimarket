# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28970 -- the advertisement carries free disk per drive, and placement refuses a host under its stored floor."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.admit_bars_overlay import load_admit_bars
from omnimarket.models.model_admit_bars import ModelAdmitBars
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_host_capacity_probe_request import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    HandlerHostCapacityAdvertiseEffect,
)
from tests.helpers.admit_limits import ADMIT_LIMITS, AdmitStore

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

Floors = Callable[[Mapping[str, str] | None], ModelAdmitBars]
NOW = datetime(2026, 12, 23, 15, 31, 24, tzinfo=UTC)
GIB = 1024**3

MOUNTS = """\
/dev/nvme0n1p2 / ext4 rw,relatime 0 0
/dev/nvme0n1p1 /boot/efi vfat rw,relatime 0 0
/dev/nvme1n1p1 /data ext4 rw,relatime 0 0
/dev/nvme1n1p1 /var/lib/docker ext4 rw,relatime 0 0
/dev/loop0 /snap/core/1 squashfs ro,nodev 0 0
/dev/sda1 /mnt/archive ext4 ro,relatime 0 0
/dev/sdb1 /mnt/my\\040disk ext4 rw 0 0
tmpfs /run tmpfs rw 0 0
server:/export /mnt/nfs nfs4 rw 0 0
"""


def _ad(host: str, **drives_gib: float) -> ModelHostCapacityAdvertisement:
    """A healthy host; ``drives_gib`` maps a mount name (``root`` is ``/``) to its free GiB."""
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=32,
        load1=1.0,
        mem_available_bytes=64 * GIB,
        tools=[
            "git",
            *(
                f"disk-free:{int(gib * GIB)}:/{'' if name == 'root' else name}"
                for name, gib in drives_gib.items()
            ),
        ],
        advertised_at=NOW,
        cadence_seconds=10,
    )


def _place(
    *ads: ModelHostCapacityAdvertisement,
    floors: Floors,
    **request: object,
) -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(
            ModelLabHostRow(name=ad.host_name, target=ad.host_name) for ad in ads
        )
    )
    placer = HandlerLabPoolPlace(
        environ={}, down_hosts=lambda: (), floors_source=floors
    )
    return placer.handle(
        ModelLabPoolPlaceRequest(
            advertisements=ads, evaluated_at=NOW, table=table, **request
        )
    )


def _stored(**floors: object) -> Floors:
    """The floors a settings store holding the admission limits plus ``floors`` answers."""
    store = AdmitStore({"admit": {**ADMIT_LIMITS, **floors}})
    return lambda environ: load_admit_bars(environ, store=store)


def _floors(**hosts: float) -> Floors:
    return _stored(disk_floor_hosts=hosts)


def _advertised_drives(
    text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unreadable: str = ""
) -> dict[str, int]:
    mounts = tmp_path / "mounts"
    mounts.write_text(text, encoding="utf-8")
    real = os.statvfs("/")

    def statvfs(mount: str) -> os.statvfs_result:
        if mount == unreadable:
            raise OSError("unreadable")
        return real

    handler = HandlerHostCapacityAdvertiseEffect()
    handler.mounts_file = mounts
    monkeypatch.setattr(os, "statvfs", statvfs)
    tools = handler._disk_free_tools()
    return {tool.split(":", 2)[2]: int(tool.split(":", 2)[1]) for tool in tools}


def test_one_writable_mount_is_read_per_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    free = _advertised_drives(MOUNTS, tmp_path, monkeypatch)
    assert sorted(free) == ["/", "/data", "/mnt/my disk"]


def test_a_drive_that_cannot_be_read_gives_no_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    free = _advertised_drives(MOUNTS, tmp_path, monkeypatch, unreadable="/data")
    assert sorted(free) == ["/", "/mnt/my disk"]


def test_the_advertisement_carries_free_disk_per_drive() -> None:
    ad = HandlerHostCapacityAdvertiseEffect().handle(
        ModelHostCapacityProbeRequest(
            host_name="worker-a", tools=["git"], cadence_seconds=10
        )
    )
    assert any(
        tool.startswith("disk-free:") and tool.endswith(":/") for tool in ad.tools
    )


def test_a_host_under_its_floor_is_given_no_unit_and_the_cause_is_named() -> None:
    result = _place(
        _ad("worker-a", root=500, data=10), floors=_floors(**{"worker-a": 120})
    )
    assert not result.placed
    assert result.refusal is EnumRefusalReason.DISK_FLOOR
    assert result.verdicts[0].cause is EnumRefusalReason.DISK_FLOOR
    assert "/data has 10.0 GiB free" in result.verdicts[0].reason
    assert "120 GiB floor" in result.verdicts[0].reason


def test_a_host_over_its_floor_is_placed_and_the_floor_is_per_host() -> None:
    ads = (_ad("worker-a", root=50), _ad("worker-b", root=50))
    result = _place(*ads, floors=_floors(**{"worker-a": 120, "worker-b": 20}))
    assert result.host_name == "worker-b"


def test_the_default_floor_covers_a_host_the_record_does_not_name() -> None:
    result = _place(_ad("worker-a", root=50), floors=_stored(disk_floor_free_gb=100))
    assert result.refusal is EnumRefusalReason.DISK_FLOOR


@pytest.mark.parametrize("pin", [{"strict_host": True}, {"read_only": True}])
def test_a_pinned_host_under_its_floor_is_refused(pin: dict[str, bool]) -> None:
    result = _place(
        _ad("worker-a", root=5),
        floors=_floors(**{"worker-a": 120}),
        only_host="worker-a",
        **pin,
    )
    assert result.refusal is EnumRefusalReason.DISK_FLOOR


def test_a_preferred_host_under_its_floor_falls_through_to_another() -> None:
    ads = (_ad("worker-a", root=5), _ad("worker-b", root=500))
    result = _place(*ads, floors=_floors(**{"worker-a": 120}), only_host="worker-a")
    assert (result.host_name, result.replaced_from) == ("worker-b", "worker-a")


def test_no_disk_reading_or_no_stored_floor_refuses_nothing() -> None:
    assert _place(_ad("worker-a"), floors=_floors(**{"worker-a": 120})).placed
    assert _place(_ad("worker-a", root=1), floors=_stored()).placed


@pytest.mark.parametrize(
    "store",
    [
        AdmitStore(ConnectionError("no store")),
        AdmitStore({"admit": {**ADMIT_LIMITS, "disk_floor_free_gb": "lots"}}),
    ],
    ids=["unreadable", "invalid"],
)
def test_floors_that_cannot_be_read_refuse_the_unit(store: AdmitStore) -> None:
    result = _place(
        _ad("worker-a", root=500),
        floors=lambda environ: load_admit_bars(environ, store=store),
    )
    assert result.refusal is EnumRefusalReason.ADMISSION_LIMITS_UNREAD
    assert "disk floors" in result.detail
