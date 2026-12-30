# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The watermark tests read the byte share from an injected usage; the inode share is injected the same way.

A test that does not inject ``inodes`` must not read the real filesystem of whichever host runs it (a lab host short of
inodes would turn every unrelated watermark test red), so the default inode reader reads a healthy filesystem here.
Tests of the inode alarm inject their own readings and are not affected.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)


@pytest.fixture(autouse=True)
def _healthy_inodes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        handler_lab_disk_watermark,
        "inode_usage",
        lambda _path: InodeUsage(1_000_000, 500_000),
    )


@pytest.fixture(autouse=True)
def _no_dead_cleanup_units(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that does not inject ``cleanup_units`` must not read the real systemd of the host that runs it (OMN-26097)."""
    monkeypatch.setattr(
        handler_lab_disk_watermark, "check_cleanup_units", lambda **_k: ()
    )


@pytest.fixture(autouse=True)
def _no_mounts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that does not inject ``mounts`` must not read the volumes of the host that runs it (OMN-28174)."""
    monkeypatch.setattr(handler_lab_disk_watermark, "_mounts", lambda: "")


@pytest.fixture(autouse=True)
def _no_ledger_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a host whose environment names the ledger route the command line would write rows and post alarms (OMN-28174)."""
    monkeypatch.delenv("ONEX_LEDGER_BUS_APPEND_COMMAND", raising=False)


@pytest.fixture(autouse=True)
def _no_volume_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test of another fault holds no volume floor: its small volumes would add rows and read the settings store
    (OMN-28167). The floor's own test file replaces this fixture."""
    monkeypatch.setattr(
        handler_lab_disk_watermark.HandlerLabDiskWatermark,
        "_volume_floor",
        lambda *_a: ([], ()),
    )


@pytest.fixture(autouse=True)
def _stored_floor(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The free space floor the settings store holds for the test's host (OMN-28167), never the real store.

    A module whose volumes are another size names its own ``STORED_FLOOR_GB``.
    """
    floor = getattr(request.module, "STORED_FLOOR_GB", 10.5)
    monkeypatch.setattr(
        handler_lab_disk_watermark.HandlerLabDiskWatermark,
        "_floor_gb",
        lambda _self, _host: floor,
    )
