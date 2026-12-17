# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the R1 scenario tick is an hourly systemd unit that does not run at load (OMN-27762).

The hourly tick is start_interval with run_at_load false, which the systemd handler renders as a calendar slot grid: the timer
fires on the hour, never at install and never moved by a daemon reload. The generic unit tests (environment file, no ONEX_SCENARIO_ variable,
install and refusal) cover the unit in test_scenario_r3_r5_r8_units.py.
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
from tests.nodes.node_host_installer_registry_units.test_scenario_r3_r5_r8_units import (
    UNITS,
    _checkout,
)

pytestmark = pytest.mark.unit

UNIT = "scenario-r1-systemd"


def test_the_r1_unit_is_hourly_and_does_not_run_at_load() -> None:
    schedule = load_units()[UNIT]["schedule"]
    assert schedule["start_interval"] == 3600
    assert schedule["run_at_load"] is False


def test_the_r1_install_renders_a_calendar_timer_and_no_run_at_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    spec = UNITS[UNIT]
    path, revision = _checkout(tmp_path, spec["entry"])
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            ledger_host_name="lab-host",
            workspace_config_root=str(tmp_path / "config"),
        )
    )
    assert result.status == "success", result.stderr
    timer = (
        tmp_path / "home" / ".config/systemd/user" / f"{spec['label']}.timer"
    ).read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 00/1:00:00\n" in timer
    assert "OnUnitActiveSec=3600" in timer
    assert "OnActiveSec" not in timer
