# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An installed unit that lacks a required input is refused by name before its next run (OMN-27963).

A change made ``ONEX_DEV_READINESS_PORT`` required after the R8 and R9 units were installed. ``--install`` refuses a
unit without it, but nothing read the units already installed, so the first refusal was the scheduled run itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.required_inputs import (
    missing_required_inputs,
    units_missing_inputs,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)
from tests.nodes.node_host_installer_registry_units.test_scenario_r3_r5_r8_units import (
    UNITS,
    _checkout,
)

UNIT = "scenario-r9-systemd"
PORT = "ONEX_DEV_READINESS_PORT"

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    monkeypatch.delenv("ONEX_DEV_READINESS_HOST", raising=False)
    monkeypatch.delenv(PORT, raising=False)


def _installed(tmp_path: Path) -> tuple[dict, Path, str]:
    """Install the R9 unit with both readiness inputs; return the request fields, the service file and the label."""
    spec = UNITS[UNIT]
    path, revision = _checkout(tmp_path, spec["entry"])
    fields = {
        "unit": UNIT,
        "project_path": str(path),
        "expected_revision": revision,
        "path_overrides": {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "overlay-root")},
        "ledger_host_name": "lab-a",
        "dev_readiness_host": "lab-b",
        "dev_readiness_port": "9999",
        "workspace_config_root": str(tmp_path / "config"),
    }
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(tmp_path, mode="install", **fields)
    )
    assert result.status == "success", result.stderr
    label = spec["label"]
    service = tmp_path / "home/.config/systemd/user" / f"{label}.service"
    return fields, service, label


def _drop_port(service: Path) -> None:
    """The unit as it was installed before the port became required."""
    text = service.read_text(encoding="utf-8")
    assert f' "{PORT}=9999"' in text
    service.write_text(text.replace(f' "{PORT}=9999"', ""), encoding="utf-8")


def _status(tmp_path: Path, fields: dict) -> str:
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(tmp_path, mode="status", **fields)
    )
    return f"{result.status}\n{result.stdout}"


def test_status_is_silent_about_inputs_when_the_unit_carries_them(
    tmp_path: Path,
) -> None:
    fields, _service, _label = _installed(tmp_path)
    assert "MISSING INPUT" not in _status(tmp_path, fields)


def test_status_refuses_an_installed_unit_that_lacks_the_port_and_names_it(
    tmp_path: Path,
) -> None:
    fields, service, label = _installed(tmp_path)
    _drop_port(service)
    out = _status(tmp_path, fields)
    assert out.startswith("failure")
    assert f"{label} MISSING INPUT: {PORT} unset" in out


def test_a_value_in_the_unit_environment_file_counts(tmp_path: Path) -> None:
    _fields, service, label = _installed(tmp_path)
    _drop_port(service)
    spec = {"required_environment_inputs": [PORT], "environment_file": "unit.env"}
    home = tmp_path / "home"
    assert missing_required_inputs(home, spec, label) == (PORT,)
    (home / "unit.env").write_text(f"{PORT}=9999\n", encoding="utf-8")
    assert missing_required_inputs(home, spec, label) == ()


def test_every_install_record_on_the_host_is_read(tmp_path: Path) -> None:
    _fields, service, label = _installed(tmp_path)
    root = tmp_path / "registry"
    record = root / ".onex_state/delegation-scenario-r9" / f"{UNIT}.installed.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"label": label}), encoding="utf-8")
    home = tmp_path / "home"
    assert units_missing_inputs(root, home) == []
    _drop_port(service)
    assert units_missing_inputs(root, home) == [(UNIT, (PORT,))]
    service.unlink()
    assert units_missing_inputs(root, home) == []
