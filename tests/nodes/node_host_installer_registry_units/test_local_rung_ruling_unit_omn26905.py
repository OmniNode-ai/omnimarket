# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the local rung ruling check is a declared hourly systemd unit (OMN-26905).

The ruling that ordinary local delegation is answered by the ruled local model had a finding in the delegation-health
node and nothing that ran it. The unit runs the tick module; this test checks the declaration against the module it
runs (the seam) and against the actor the ledger row carries.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from omnimarket.nodes.node_delegation_health_compute.runtime_local_rung_ruling_tick import (
    ACTOR,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

UNIT = "local-rung-ruling-systemd"
REPO = Path(__file__).resolve().parents[3]


def test_the_unit_is_declared_and_runs_the_tick_module() -> None:
    unit = load_units()[UNIT]
    assert unit["kind"] == "registry_module_tick"
    assert unit["platform"] == "systemd"
    assert (REPO / unit["entry_file"]).is_file()
    module = importlib.import_module(unit["module"])
    assert callable(module.main)
    assert unit["probe_argv"] == ["--probe"]


def test_the_row_actor_is_the_units_own_label() -> None:
    unit = load_units()[UNIT]
    assert f"timer:{unit['label']}" == ACTOR


def test_the_unit_carries_the_bus_ledger_append_command_and_runs_hourly() -> None:
    unit = load_units()[UNIT]
    assert (
        "work_ledger_bus.cli append"
        in unit["environment"]["ONEX_LEDGER_BUS_APPEND_COMMAND"]
    )
    assert unit["schedule"]["start_interval"] == 3600
    assert unit["tick_no_sync"] is True
