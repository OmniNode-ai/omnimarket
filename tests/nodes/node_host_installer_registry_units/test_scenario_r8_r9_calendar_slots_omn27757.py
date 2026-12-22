# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""R8 and R9 run on the calendar slot grid and not at load (OMN-27757).

A clone sync that installs a new head reloads the host's units. A timer that carries OnActiveSec=1s runs again on every reload, so
R8 ran about 33 times a day against 4 by schedule and ran inside lane work, and R9 ran in the same second as R8 and the rest of the
reload burst. A calendar slot with Persistent=true does not move on a reload.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_run_at_load_false_calendar_omn26097 import (
    render_timer,
)

pytestmark = pytest.mark.unit

SLOTS = {
    "scenario-r8-systemd": "*-*-* 00/6:00:00",
    "scenario-r9-systemd": "*-*-* 00/1:00:00",
}


@pytest.mark.parametrize("name", sorted(SLOTS))
def test_the_unit_does_not_run_at_load(name: str) -> None:
    assert load_units()[name]["schedule"]["run_at_load"] is False


@pytest.mark.parametrize("name", sorted(SLOTS))
def test_the_timer_is_the_persistent_calendar_slot_and_never_a_load_run(
    tmp_path: Path, name: str
) -> None:
    timer = render_timer(tmp_path, name, load_units()[name])
    lines = timer.splitlines()
    assert f"OnCalendar={SLOTS[name]}" in lines
    assert "Persistent=true" in lines
    assert not [line for line in lines if line.startswith("OnActiveSec=")]


@pytest.mark.parametrize("name", sorted(SLOTS))
def test_registry_units_scenario_timers_calendar(tmp_path: Path, name: str) -> None:
    """The ticket's falsifier: a rendered scenario timer is the persistent calendar slot and never carries OnActiveSec=1s."""
    unit = load_units()[name]
    assert unit["schedule"]["run_at_load"] is False
    timer = render_timer(tmp_path, name, unit)
    assert "OnActiveSec=1s" not in timer
    assert f"OnCalendar={SLOTS[name]}" in timer.splitlines()
    assert "Persistent=true" in timer.splitlines()
