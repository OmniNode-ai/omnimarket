# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: no tick unit syncs a canonical clone's venv (OMN-19998).

A launchd job that runs `uv run --frozen --project <clone>` without `--no-sync` syncs the clone's environment
back to that clone's own lock on every tick, which swaps packages under the other jobs and the dispatch venv
mid-run (the omnibase-core swap behind a ModuleNotFoundError). Every registry_module_tick unit therefore declares
tick_no_sync, and its rendered launchd job carries `--no-sync`.
"""

from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)

pytestmark = pytest.mark.unit

TICK_UNITS = {
    name: unit
    for name, unit in load_units().items()
    if unit.get("kind") == "registry_module_tick"
}
LAUNCHD_TICK_UNITS = sorted(
    name for name, unit in TICK_UNITS.items() if unit.get("platform") == "launchd"
)


def _render_launchd(tmp_path: Path, name: str) -> dict[str, Any]:
    request = ModelRegistryUnitsRequest(
        unit=name,
        home=str(tmp_path),
        registry_root=str(tmp_path),
        workspace_config_root=str(tmp_path),
        plans_path=str(tmp_path),
        marketplace_root=str(tmp_path),
        ledger_host_name="test-host",
        path_overrides={
            variable: "test-host"
            for variable in TICK_UNITS[name].get("environment_path_overrides") or []
            if variable == "LAB_WORK_HOST_NAME"
        },
    )
    handler = HandlerRegistryUnits(
        lambda argv: subprocess.CompletedProcess(argv, 0, "test-user", "")
    )
    text = handler.render(request, TICK_UNITS[name], tmp_path, "uv", "python")
    return plistlib.loads(text.encode())


def test_the_positive_control_finds_the_units() -> None:
    assert "factory-floor-publish" in LAUNCHD_TICK_UNITS
    assert "silent-failure-alarm" in LAUNCHD_TICK_UNITS
    assert "consumer-group-guard" in LAUNCHD_TICK_UNITS


@pytest.mark.parametrize("name", sorted(TICK_UNITS))
def test_every_tick_unit_declares_tick_no_sync(name: str) -> None:
    assert TICK_UNITS[name].get("tick_no_sync") is True, name


@pytest.mark.parametrize("name", LAUNCHD_TICK_UNITS)
def test_every_rendered_launchd_tick_runs_uv_with_no_sync(
    tmp_path: Path, name: str
) -> None:
    args = _render_launchd(tmp_path, name)["ProgramArguments"]
    assert "uv" in args
    assert "--no-sync" in args, args
