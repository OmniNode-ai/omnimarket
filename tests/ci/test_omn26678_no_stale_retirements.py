# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26678: the contract retires no item that no longer exists.

The omnibase_infra contract for this ticket once carried ``dod-omn26678-retry-sha`` and
``dod-omn26678-retry-sha-control`` bound to a criterion the ticket no longer has. This
contract retired them through ``supersedes_ac_binding``. The infra contract was then
aligned to the live ticket and those items are gone, so the verifier refuses each
retirement (``RETIREMENT_TARGET_UNKNOWN``) and the Done gate cannot read the contract.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "contracts" / "OMN-26678.yaml"
LOCK = REPO_ROOT / "uv.lock"
PYDANTIC_ADVISORY_FIXED_IN = (2, 14, 4)
GONE_ITEMS = {
    "omnibase_infra:dod-omn26678-retry-sha",
    "omnibase_infra:dod-omn26678-retry-sha-control",
}


def stale_retirements(contract: dict[str, Any]) -> list[str]:
    """Every retirement that names an infra item the infra contract no longer carries."""
    found: list[str] = []
    for item in contract.get("dod_evidence") or []:
        for entry in item.get("supersedes_ac_binding") or []:
            if str(entry.get("item")) in GONE_ITEMS:
                found.append(f"{item.get('id')} retires {entry.get('item')}")
    return found


def test_contract_retires_no_vanished_infra_item() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert stale_retirements(contract) == []


def test_control_a_retirement_of_a_gone_item_is_found() -> None:
    synthetic = {
        "dod_evidence": [
            {
                "id": "x",
                "supersedes_ac_binding": [
                    {"item": "omnibase_infra:dod-omn26678-retry-sha"}
                ],
            }
        ]
    }
    assert stale_retirements(synthetic) == [
        "x retires omnibase_infra:dod-omn26678-retry-sha"
    ]


def locked_version(lock: dict[str, Any], name: str) -> tuple[int, ...]:
    """The locked version of one package, as a tuple of ints."""
    for package in lock.get("package") or []:
        if package.get("name") == name:
            return tuple(int(part) for part in str(package["version"]).split("."))
    raise AssertionError(f"{name} is not in the lock")


def test_lock_carries_the_pydantic_advisory_fix() -> None:
    """The dependency security scan refuses pydantic below 2.14.4; the change carries the lock that clears it."""
    lock = tomllib.loads(LOCK.read_text(encoding="utf-8"))
    assert locked_version(lock, "pydantic") >= PYDANTIC_ADVISORY_FIXED_IN


def test_control_an_old_pydantic_lock_is_found() -> None:
    synthetic = {"package": [{"name": "pydantic", "version": "2.13.5"}]}
    assert locked_version(synthetic, "pydantic") < PYDANTIC_ADVISORY_FIXED_IN
