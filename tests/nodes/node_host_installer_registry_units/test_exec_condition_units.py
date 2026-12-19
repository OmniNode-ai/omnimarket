# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Registry units that carry an ExecCondition line for the watcher serve service.

Units job-log-filler-systemd, review-gate-context-probe-systemd, and landing-join-j8-systemd must render with
the line 'ExecCondition=/usr/bin/systemctl --user -q is-active onex-pr-watcher-serve.service'.
A control unit (overlay-store-refresh-systemd) must not contain that line.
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

pytestmark = pytest.mark.unit

EXEC_CONDITION_LINE = (
    "ExecCondition=/usr/bin/systemctl --user -q is-active onex-pr-watcher-serve.service"
)

CONDITION_UNITS = (
    "job-log-filler-systemd",
    "review-gate-context-probe-systemd",
    "landing-join-j8-systemd",
)

CONTROL_UNIT = "overlay-store-refresh-systemd"


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


@pytest.mark.parametrize("unit_name", CONDITION_UNITS)
def test_unit_renders_with_exec_condition_line(tmp_path: Path, unit_name: str) -> None:
    """Each condition unit must contain the ExecCondition line in its rendered systemd service."""
    unit = load_units()[unit_name]
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        base.request(
            tmp_path,
            unit=unit_name,
            path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "skill_roots")},
        ),
        unit,
        tmp_path / "registry",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    assert EXEC_CONDITION_LINE in service


def test_control_unit_does_not_render_exec_condition_line(
    tmp_path: Path,
) -> None:
    """The control unit overlay-store-refresh-systemd must not contain the ExecCondition line."""
    unit = load_units()[CONTROL_UNIT]
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        base.request(tmp_path, unit=CONTROL_UNIT),
        unit,
        tmp_path / "registry",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    assert EXEC_CONDITION_LINE not in service
