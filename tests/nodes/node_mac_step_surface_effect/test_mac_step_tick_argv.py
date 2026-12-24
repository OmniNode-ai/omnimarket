# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Both Mac-step ticks accept the argv the registry unit installer renders (OMN-27737)."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest

from omnimarket.nodes.node_mac_step_surface_effect import (
    runtime_mac_step_run_tick,
    runtime_mac_step_surface_tick,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "tick", [runtime_mac_step_surface_tick, runtime_mac_step_run_tick]
)
def test_tick_accepts_the_installer_argv(tick: ModuleType, tmp_path: Path) -> None:
    argv = ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path), "--probe"]
    assert tick.main(argv) == 0
