# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the daily cold store launchd unit of the operator Mac."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

UNIT = "host-retention-cold-store-launchd"
MODULE = (
    "omnimarket.nodes.node_host_retention_effect.runtime_host_retention_cold_store_tick"
)
ENTRY = "src/omnimarket/nodes/node_host_retention_effect/runtime_host_retention_cold_store_tick.py"


def test_the_unit_runs_the_cold_store_tick_once_a_day_with_no_move_flag() -> None:
    unit = load_units()[UNIT]
    assert unit["platform"] == "launchd"
    assert unit["module"] == MODULE
    assert unit["entry_file"] == ENTRY
    assert (Path(__file__).parents[3] / ENTRY).is_file()
    assert unit["schedule"]["start_interval"] == 86400
    assert unit["schedule"]["run_at_load"] is False
    # Dry run until the operator names the drive is the overlay's unset archive_target; the unit carries no flag that moves files.
    assert "args" not in unit
    assert "dry_run" not in str(unit).lower()
    assert unit["environment_inputs"] == {"ONEX_HOST_NAME": "ledger_host_name"}


def test_the_unit_does_not_share_a_label_or_state_with_the_uv_cache_unit() -> None:
    units = load_units()
    cold, uv = units[UNIT], units["host-retention-uv-cache-launchd"]
    assert cold["label"] != uv["label"]
    assert cold["state_directory"] != uv["state_directory"]
    assert cold["evidence_file"] != uv["evidence_file"]
