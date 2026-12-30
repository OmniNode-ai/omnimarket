# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Mac-step run pass is a declared launchd unit that fires every 300 seconds (OMN-27861)."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

UNIT = "mac-step-run"
MODULE = "omnimarket.nodes.node_mac_step_surface_effect.runtime_mac_step_run_tick"


def test_launchd_unit_declared() -> None:
    declared = load_units()[UNIT]
    assert declared["platform"] == "launchd"
    assert declared["kind"] == "registry_module_tick"
    assert declared["label"] == "ai.omninode.mac-step-run"
    assert declared["schedule"]["start_interval"] == 300
    assert declared["module"] == MODULE
    assert declared["probe_argv"] == ["--probe"]
    assert 0 < declared["run_timeout_s"] <= 300
    assert declared["tick_no_sync"] is True
