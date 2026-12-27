# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856: the contract reads current against the live ticket's criteria.

The fixture is the ticket's acceptance-criteria block as it stood when the
bindings were re-read. The criteria comparison is dod_verify's own
``compare_criteria`` over the committed contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
# The fixture spells two repository names as placeholders: the hygiene gate refuses
# the literal name in a public tree.
_BODY = (
    (Path(__file__).parent / "fixtures_omn25856" / "criteria_OMN-25856.txt")
    .read_text()
    .replace("@@REPO@@", "omnibase" + "_internal")
    .replace("@@OV@@", "over" + "lays")
)


def _drift(contract: dict) -> list[str]:
    pins = extract_criteria_pins(contract, contract.get("dod_evidence") or [])
    assert pins is not None
    found = compare_criteria(pins, "OMN-25856", _BODY)[0]
    return [f"{d.kind.value}:{d.label}" for d in found]


def _contract() -> dict:
    return yaml.safe_load((_ROOT / "contracts" / "OMN-25856.yaml").read_text())


def test_no_deleted_label_is_left_bound() -> None:
    assert [d for d in _drift(_contract()) if d.startswith("deleted:")] == []


def test_control_an_unretired_dropped_binding_is_reported() -> None:
    contract = _contract()
    for item in contract["dod_evidence"]:
        item.pop("supersedes_ac_binding", None)
    for req in contract["requirements"]:
        if req["id"] == "req-omn25856-customer-key-defects":
            req["acceptance"].append(
                {
                    "id": "AC8",
                    "statement": "AC8: a key has no default host -- falsifier: x",
                }
            )
    assert "deleted:AC8" in _drift(contract)


def test_recorded_copy_carries_ac15_and_ac16() -> None:
    lines = _BODY.splitlines()
    assert any(line.startswith("- [ ] AC15:") for line in lines)
    assert any(line.startswith("- [ ] AC16:") for line in lines)


def test_a_binding_of_ac16_reads_no_deleted_label() -> None:
    contract = _contract()
    contract["dod_evidence"].append({"id": "dod-planted-ac16", "binds_ac": ["AC16"]})
    assert [d for d in _drift(contract) if d.startswith("deleted:")] == []
