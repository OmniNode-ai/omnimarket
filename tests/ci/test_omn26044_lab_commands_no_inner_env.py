# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26044: no lab-work command in the contract carries an inner env.

The lab host refuses env as an executable, so a command written as
``onex lab-work run ... -- env NAME=value uv run ...`` fails there. The outer env
before ``onex`` stays; only the command after the double dash must not start with env.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26044.yaml"
INNER_ENV = re.compile(r"onex lab-work run\b.*?\s--\s+env\s")


def _inner_env_commands(contract: dict[str, object]) -> list[str]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    found: list[str] = []
    for item in items:
        for check in item.get("checks") or []:
            value = str(check.get("check_value", ""))
            if INNER_ENV.search(value):
                found.append(str(item["id"]))
    return found


def test_contract_lab_commands_carry_no_inner_env() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _inner_env_commands(contract) == []


def test_contract_still_carries_lab_work_commands() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    values = [
        str(check.get("check_value", ""))
        for item in contract["dod_evidence"]
        for check in item.get("checks") or []
    ]
    assert sum("onex lab-work run" in value for value in values) >= 2


def test_seeded_control_an_inner_env_is_read() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    contract["dod_evidence"].append(
        {
            "id": "seeded",
            "checks": [
                {
                    "check_type": "command",
                    "check_value": "onex lab-work run --repo r --kind test -- env A=1 uv run pytest",
                }
            ],
        }
    )
    assert _inner_env_commands(contract) == ["seeded"]
