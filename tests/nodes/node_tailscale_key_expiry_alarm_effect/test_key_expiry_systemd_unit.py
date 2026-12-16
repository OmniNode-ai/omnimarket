# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The key-expiry alarm has a systemd unit a lab host can load, and a host that has not loaded it fails loudly."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units import (
    runtime_registry_units_cli as cli,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)

pytestmark = pytest.mark.unit

LAUNCHD = "tailscale-key-expiry-alarm"
TWIN = "tailscale-key-expiry-alarm-systemd"
MODULE = (
    "omnimarket.nodes.node_tailscale_key_expiry_alarm_effect.runtime_key_expiry_tick"
)


def test_key_expiry_unit_has_a_systemd_twin_with_the_same_tick() -> None:
    units = load_units()
    assert TWIN in units, "no systemd unit: a lab host cannot load the key-expiry alarm"
    spec = units[TWIN]
    assert spec["platform"] == "systemd"
    assert spec["kind"] == "registry_module_tick"
    assert spec["module"] == MODULE == units[LAUNCHD]["module"]
    assert spec["entry_file"] == units[LAUNCHD]["entry_file"]
    assert spec["schedule"]["start_interval"] == 21600
    assert spec["probe_argv"] == ["--probe"]
    assert (Path(__file__).resolve().parents[3] / spec["entry_file"]).is_file()


def test_key_expiry_unit_is_listed_as_systemd(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["--list-units"]) == 0
    listed = {
        parts[0]: parts[1]
        for parts in (line.split() for line in capsys.readouterr().out.splitlines())
    }
    assert listed.get(TWIN) == "systemd"


def test_key_expiry_unit_dry_run_renders_service_and_six_hour_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == "/usr/bin/python3.12",
    )
    request = ModelRegistryUnitsRequest(
        unit=TWIN,
        home=str(tmp_path / "home"),
        registry_root=str(tmp_path / "omni"),
        mode="dry-run",
    )
    result = HandlerRegistryUnits(
        lambda argv: subprocess.CompletedProcess(argv, 0, "", "")
    ).handle(request)
    assert result.exit_code == 0, result.stderr
    assert "[Service]" in result.stdout
    assert "[Timer]" in result.stdout
    assert MODULE in result.stdout
    assert "21600" in result.stdout


def test_key_expiry_unit_status_fails_loudly_when_the_timer_is_not_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == "/usr/bin/python3.12",
    )

    def runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 3, "inactive\n", "")

    request = ModelRegistryUnitsRequest(
        unit=TWIN,
        home=str(tmp_path / "home"),
        registry_root=str(tmp_path / "omni"),
        mode="status",
    )
    result = HandlerRegistryUnits(runner).handle(request)
    assert result.exit_code != 0
    assert "NOT LOADED" in result.stdout
    assert "NOT RUNNING" in result.stdout
