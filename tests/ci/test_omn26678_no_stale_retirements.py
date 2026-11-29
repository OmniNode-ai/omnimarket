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

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "contracts" / "OMN-26678.yaml"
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
