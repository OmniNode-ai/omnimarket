# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24484 AC3: the contract's accepted AC3 binding pins the live criterion line."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[4] / "contracts/OMN-24484.yaml"
_AC3_ITEM = "dod-omn24484-ac3"
_LIVE_AC3 = (
    "AC3: a receipt survives a release and a take over compares against a retained "
    "epoch, shown over several ticks -- falsifier: pytest "
    "tests/unit/nodes/node_lease_receipt_reducer/test_retained_state.py -q"
)


def _contract() -> dict[str, Any]:
    return yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))


def _pinned_hash(contract: dict[str, Any]) -> str | None:
    provenance = (contract.get("context") or {}).get("ac_binding_provenance") or {}
    for entry in provenance.get(_AC3_ITEM) or []:
        if entry.get("label") == "AC3":
            return str(entry["criterion_hash"])
    return None


def test_ac3_binding_pins_the_live_criterion_line() -> None:
    expected = hashlib.sha256(_LIVE_AC3.encode()).hexdigest()
    assert _pinned_hash(_contract()) == expected


def test_ac3_binding_is_accepted_by_a_second_lane() -> None:
    entry = _contract()["context"]["ac_binding_provenance"][_AC3_ITEM][0]
    assert entry["accepted_by"] != entry["proposed_by"]


def test_ac3_criterion_in_the_contract_is_the_live_line() -> None:
    ac3 = next(
        a
        for req in _contract()["requirements"]
        for a in req["acceptance"]
        if a["id"] == "AC3"
    )
    assert ac3["statement"] == _LIVE_AC3


def test_detector_refuses_a_drifted_hash() -> None:
    drifted = {
        "context": {
            "ac_binding_provenance": {
                _AC3_ITEM: [{"label": "AC3", "criterion_hash": "0" * 64}]
            }
        }
    }
    assert _pinned_hash(drifted) != hashlib.sha256(_LIVE_AC3.encode()).hexdigest()
    assert _pinned_hash({}) is None
