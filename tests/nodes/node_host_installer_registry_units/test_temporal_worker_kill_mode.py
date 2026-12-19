# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The temporal worker unit leaves the processes it started running when it restarts (OMN-24448).

The landing controller tick and every fix worker it starts run inside this unit's cgroup. With the default
KillMode=control-group a restart of the unit (the installer restarts a simple unit whose text changed) SIGTERMs every
worker. The unit declares kill_mode process, so a restart ends only the unit's main process.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)
from tests.nodes.node_host_installer_registry_units.test_service_type_unit import (
    linux_host,
    request,
)

__all__ = ["linux_host"]

pytestmark = pytest.mark.unit

UNIT = "temporal-worker-systemd"


def _render(tmp_path: Path, unit: dict[str, object]) -> str:
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        request(tmp_path, UNIT),
        unit,
        tmp_path / "omni",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    return service


def test_the_unit_declares_kill_mode_process() -> None:
    assert load_units()[UNIT]["kill_mode"] == "process"


def test_the_rendered_service_text_carries_kill_mode_process(tmp_path: Path) -> None:
    assert "KillMode=process\n" in _render(tmp_path, load_units()[UNIT])


def test_the_kill_mode_line_is_the_only_difference_it_makes(tmp_path: Path) -> None:
    unit = load_units()[UNIT]
    declared = _render(tmp_path, unit)
    undeclared = _render(tmp_path, unit | {"kill_mode": ""})
    assert "KillMode" not in undeclared
    assert declared.replace("KillMode=process\n", "") == undeclared.rstrip("\n") + "\n"
