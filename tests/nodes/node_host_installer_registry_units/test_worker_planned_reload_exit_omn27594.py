# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The temporal worker unit counts its own reload exit as a planned restart, not a failure (OMN-27594).

The worker exits EXIT_REVISION_ADVANCED (75) when the code it serves moved. With only Restart=on-failure systemd marks
that exit failed, so the unit-failure handler runs for every reload and a crash cannot be told from one. The unit
declares planned_restart_exit_status, rendered as SuccessExitStatus (not failed) and RestartForceExitStatus (still
started again, which Restart=on-failure would no longer do for an exit counted as success).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.runtime_temporal_worker import (
    EXIT_REVISION_ADVANCED,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)
from tests.nodes.node_host_installer_registry_units.test_service_type_unit import (
    linux_host,
    request,
)

__all__ = ["linux_host"]

pytestmark = pytest.mark.unit

UNIT = "temporal-worker-systemd"
KEY = "planned_restart_exit_status"


def _render(tmp_path: Path, unit: dict[str, object]) -> str:
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        request(tmp_path, UNIT),
        unit,
        tmp_path / "omni",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    return service


def _values(service: str, key: str) -> list[str]:
    return [
        line.partition("=")[2]
        for line in service.splitlines()
        if line.startswith(f"{key}=")
    ]


def test_the_unit_declares_the_workers_own_reload_exit() -> None:
    assert load_units()[UNIT][KEY] == EXIT_REVISION_ADVANCED == 75


def test_exit_75_is_not_a_failure_and_still_restarts(tmp_path: Path) -> None:
    service = _render(tmp_path, load_units()[UNIT])
    assert _values(service, "SuccessExitStatus") == ["75"]
    assert _values(service, "RestartForceExitStatus") == ["75"]


def test_exit_1_still_fails_and_restarts(tmp_path: Path) -> None:
    service = _render(tmp_path, load_units()[UNIT])
    assert _values(service, "Restart") == ["on-failure"]
    for key in ("SuccessExitStatus", "RestartForceExitStatus"):
        assert "1" not in " ".join(_values(service, key)).split()


def test_the_two_lines_are_the_only_difference_it_makes(tmp_path: Path) -> None:
    unit = load_units()[UNIT]
    undeclared = _render(tmp_path, {k: v for k, v in unit.items() if k != KEY})
    assert "ExitStatus" not in undeclared
    lines = "SuccessExitStatus=75\nRestartForceExitStatus=75\n"
    assert _render(tmp_path, unit).replace(lines, "") == undeclared


@pytest.mark.parametrize("value", [0, 1, 256, -75, True, "75", [75]])
def test_a_value_that_is_not_a_planned_exit_code_is_refused(
    tmp_path: Path, value: object
) -> None:
    with pytest.raises(ValueError, match=KEY):
        _render(tmp_path, load_units()[UNIT] | {KEY: value})


def test_a_oneshot_unit_may_not_declare_it(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=KEY):
        _render(tmp_path, load_units()[UNIT] | {"service_type": "oneshot"})


def test_a_launchd_unit_may_not_declare_it(tmp_path: Path) -> None:
    unit = {"label": "x", KEY: 75}
    with pytest.raises(ValueError, match=KEY):
        HandlerRegistryUnits(base.Recorder()).render(
            request(tmp_path, UNIT), unit, tmp_path, "/usr/bin/uv", base.LINUX_PYTHON
        )
