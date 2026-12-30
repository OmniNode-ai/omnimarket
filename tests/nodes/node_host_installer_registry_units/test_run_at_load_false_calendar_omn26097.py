# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: a run_at_load false systemd timer is a calendar slot (OMN-26097).

OnActiveSec=<interval> measures from the moment the timer unit (re)loads, so a daemon-reload moves the first run and a
host that reloads more often than the interval never runs the unit. A calendar slot with Persistent=true does not move.
"""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

DAY = 86400
UNITS = {
    name: unit
    for name, unit in load_units().items()
    if unit["platform"] == "systemd"
    and unit["kind"] == "registry_module_tick"
    and unit["schedule"]["run_at_load"] is False
}


def render_timer(tmp_path: Path, name: str, unit: dict[str, Any]) -> str:
    _service, timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        base.request(
            tmp_path,
            unit=name,
            path_overrides={},
            ledger_host_name="h-example",
            host_name="h-example",
            watcher_serve_host="h-example",
            snapshot_store_folder="/example/store",
            ledger_path="/example/ledger/rows.md",
        ),
        unit,
        tmp_path / "proj",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    return timer


def test_the_contract_declares_run_at_load_false_systemd_units() -> None:
    assert UNITS, (
        "no run_at_load false systemd unit found: the parametrised test below would test nothing"
    )


@pytest.mark.parametrize("name", sorted(UNITS))
def test_first_run_is_a_persistent_calendar_slot_not_a_relative_clock(
    tmp_path: Path, name: str
) -> None:
    timer = render_timer(tmp_path, name, UNITS[name])
    lines = timer.splitlines()
    calendar = [line for line in lines if line.startswith("OnCalendar=")]
    assert calendar, f"{name}: OnActiveSec is the only first-run line:\n{timer}"
    assert "Persistent=true" in lines
    for line in calendar:
        checked = subprocess.run(
            ["systemd-analyze", "calendar", line.removeprefix("OnCalendar=")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert checked.returncode == 0, f"{name}: {line}: {checked.stderr}"
    # The slot is relative to the clock, so OnActiveSec must not also be a first-run line of a false unit.
    assert not [line for line in lines if line.startswith("OnActiveSec=")]


def test_a_daily_interval_is_the_midnight_slot(
    tmp_path: Path,
) -> None:
    name = next(n for n, u in UNITS.items() if u["schedule"]["start_interval"] == DAY)
    assert "OnCalendar=*-*-* 00:00:00" in render_timer(tmp_path, name, UNITS[name])


def test_an_interval_that_does_not_divide_a_day_is_refused(tmp_path: Path) -> None:
    name = sorted(UNITS)[0]
    unit = copy.deepcopy(UNITS[name])
    unit["schedule"]["start_interval"] = 7
    with pytest.raises(ValueError, match="divide"):
        render_timer(tmp_path, name, unit)
