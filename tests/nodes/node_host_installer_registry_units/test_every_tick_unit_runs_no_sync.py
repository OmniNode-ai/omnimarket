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
    SYNC_COMMAND,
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
SYSTEMD_TICK_UNITS = sorted(
    name for name, unit in TICK_UNITS.items() if unit.get("platform") == "systemd"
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


def test_the_sync_pattern_finds_both_ways_a_unit_writes_an_environment() -> None:
    assert SYNC_COMMAND.search("ExecStartPre=/x/uv sync --frozen --project /p")
    assert SYNC_COMMAND.search('ExecStart="/x/uv" "run" "--frozen" "python"')


@pytest.mark.parametrize("name", SYSTEMD_TICK_UNITS)
def test_no_rendered_systemd_tick_syncs_the_linked_environment(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project's environment is a link to a read-only one (OMN-28506): a unit that syncs it does not start."""
    unit = TICK_UNITS[name]
    request = ModelRegistryUnitsRequest(
        unit=name, home=str(tmp_path), registry_root=str(tmp_path)
    )
    handler = HandlerRegistryUnits(
        lambda argv: subprocess.CompletedProcess(argv, 0, "test-user", "")
    )
    # The environment lines need this host's inputs; no command stands in them.
    monkeypatch.setattr(handler, "environment", lambda *_args: {})
    monkeypatch.setattr(handler, "environment_file", lambda *_args: "")
    monkeypatch.setattr(handler, "store_reader", lambda *_args: "")
    service, _timer = handler.render_systemd(
        request, unit, tmp_path, "/usr/bin/uv", "/usr/bin/python3.12"
    )

    assert '"/usr/bin/uv" "run"' in service
    assert SYNC_COMMAND.search(service) is None, service
