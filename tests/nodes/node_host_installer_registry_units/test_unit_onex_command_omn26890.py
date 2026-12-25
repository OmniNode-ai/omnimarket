# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No registry unit calls a venv console script that omnibase_core 0.47.85 removed (OMN-26890)."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_host_installer_registry_units/contract.yaml"
)
REMOVED_ENTRY = "venv/bin/onex"


def offenders(units: dict[str, dict[str, object]]) -> list[str]:
    return [
        f"{name}: {key}={value}"
        for name, unit in units.items()
        for key, value in (unit.get("environment") or {}).items()
        if isinstance(value, str) and REMOVED_ENTRY in value
    ]


def test_no_unit_environment_names_a_venv_onex_console_script() -> None:
    units = yaml.safe_load(CONTRACT.read_text())["units"]
    assert "lane-host-pool-snapshot-systemd" in units
    assert offenders(units) == []


def test_the_check_names_a_unit_that_calls_the_removed_script() -> None:
    bad = {
        "u": {
            "environment": {
                "ONEX_LEDGER_BUS_READ_COMMAND": "/r/.onex-dispatch-venv/bin/onex ledger query"
            }
        }
    }
    assert offenders(bad) == [
        "u: ONEX_LEDGER_BUS_READ_COMMAND=/r/.onex-dispatch-venv/bin/onex ledger query"
    ]
