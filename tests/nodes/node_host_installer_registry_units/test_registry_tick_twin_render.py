# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A launchd unit that declares ``twin: systemd`` renders the existing registry-module-tick service and timer (OMN-27511).

The twin is built from the unit's own fields, so the module, entry file and environment are written once. On a Linux host
the unit installs as a systemd service and timer named ``onex-<name>``; on the Mac it is the launchd job it always was.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    for_host_platform,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)

pytestmark = pytest.mark.unit

HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
UNIT = "consumer-group-guard"
LINUX_LABEL = "onex-consumer-group-guard"


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    if argv[-2:] == ["rev-parse", "HEAD"]:
        return subprocess.CompletedProcess(argv, 0, "d" * 40 + "\n", "")
    if argv[-1] == "-u":
        return subprocess.CompletedProcess(argv, 0, "501\n", "")
    if argv[-1] == "-un":
        return subprocess.CompletedProcess(argv, 0, "fixture-user\n", "")
    return subprocess.CompletedProcess(argv, 0, "", "")


def _request(tmp_path: Path, **kw: Any) -> ModelRegistryUnitsRequest:
    fields: dict[str, Any] = {
        "unit": UNIT,
        "home": str(tmp_path / "home"),
        "registry_root": str(tmp_path / "omni"),
        "workspace_config_root": str(tmp_path / "ws"),
    }
    fields.update(kw)
    return ModelRegistryUnitsRequest(**fields)


def test_the_declaration_carries_the_twin_field_and_no_second_copy() -> None:
    unit = load_units()[UNIT]
    assert unit["twin"] == "systemd"
    assert "systemd" not in unit


def test_a_linux_host_resolves_the_twin_from_the_units_own_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unit = load_units()[UNIT]
    monkeypatch.setattr(f"{HANDLER}.host_platform", lambda: "linux")
    resolved = for_host_platform(unit)
    assert resolved["platform"] == "systemd"
    assert resolved["label"] == LINUX_LABEL
    assert resolved["module"] == unit["module"]
    assert resolved["environment"] == unit["environment"]
    assert resolved["template"].endswith("onex-registry-module-tick.service.tmpl")
    assert resolved["timer_template"].endswith("onex-registry-module-tick.timer.tmpl")
    assert resolved["schedule"]["start_interval"] == unit["schedule"]["start_interval"]
    assert resolved["schedule"]["run_timeout_s"] == unit["run_timeout_s"]


def test_the_mac_keeps_the_launchd_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    unit = load_units()[UNIT]
    monkeypatch.setattr(f"{HANDLER}.host_platform", lambda: "darwin")
    assert for_host_platform(unit) is unit


def test_a_linux_dry_run_renders_the_service_and_timer_from_the_launchd_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(f"{HANDLER}.interpreter_present", lambda _path: True)
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    result = HandlerRegistryUnits(_run).handle(_request(tmp_path))
    assert result.exit_code == 0, result.stderr
    assert "<plist" not in result.rendered
    assert f"{LINUX_LABEL}: registry module tick" in result.rendered
    assert '"-m" "omnimarket.nodes.node_consumer_group_guard_effect"' in result.rendered
    assert "ONEX_CONSUMER_GROUP_GUARD_BUS_LANE=dev" in result.rendered
    assert "TimeoutStartSec=240" in result.rendered
    assert "OnUnitActiveSec=300" in result.rendered
