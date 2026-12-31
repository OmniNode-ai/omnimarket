# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The temporal worker unit declares the closer's bus lane, and the rendered unit holds it."""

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


def test_the_worker_unit_names_the_closer_lane(tmp_path: Path) -> None:
    unit = load_units()[UNIT]
    assert unit["environment"]["ONEX_SPRINT_CLOSER_BUS_LANE"] == "dev"
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        request(tmp_path, UNIT),
        unit,
        tmp_path / "omni",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    assert "ONEX_SPRINT_CLOSER_BUS_LANE=dev" in service
