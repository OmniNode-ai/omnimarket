# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the owner map publisher is a declared systemd unit (OMN-23391).

The owner map comes from the landing controller's state file, so it is published by a unit on the host that holds that
file and by no step of the page publish cycle. The test checks the unit against the node it runs.
"""

from __future__ import annotations

from importlib import resources

import pytest
import yaml

from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    load_runtime,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

UNIT = "floor-owner-map-publish-systemd"
NODE = "node_floor_owner_map_publish_effect"


def test_the_unit_runs_the_publisher_with_a_probe_and_its_overlay() -> None:
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["module"] == f"omnimarket.nodes.{NODE}"
    assert unit["entry_file"] == f"src/omnimarket/nodes/{NODE}/__main__.py"
    assert unit["probe_argv"] == ["--probe"]
    assert unit["tick_no_sync"] is True
    assert unit["environment"]["ONEX_SKILL_OVERLAY_ROOTS"] == "{overlays_root}"
    assert unit["environment"]["OMNIBASE_PATH"] == "{registry_root}"


def test_the_unit_names_no_host() -> None:
    assert "hosts" not in load_units()[UNIT]


def test_the_unit_keeps_the_projection_inside_its_age_bound() -> None:
    schedule = load_units()[UNIT]["schedule"]
    # The floor reads the owner map unknown past 900 s: three ticks fit inside it.
    assert schedule["start_interval"] * 3 <= 900
    assert schedule["run_timeout_s"] < schedule["start_interval"]


def test_the_page_publish_cycle_runs_no_owner_map_step() -> None:
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    steps = load_runtime().steps
    assert contract["handler"]["class"] == "HandlerFloorOwnerMapPublish"
    assert [s.name for s in steps if s.module == f"omnimarket.nodes.{NODE}"] == []
