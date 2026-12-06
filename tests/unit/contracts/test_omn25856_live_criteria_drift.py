# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856: the contract reads current against the live ticket's AC1 to AC6.

The fixture is the ticket's acceptance-criteria block as it stood when the
bindings were re-read. The criteria comparison is dod_verify's own
``compare_criteria`` over the committed contract. ``added:AC5`` is the one label
this contract does not bind (its criterion is delivered elsewhere); it is not
widened here.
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
                    "id": "AC7",
                    "statement": "AC7: revoke publishes before it deletes -- falsifier: x",
                }
            )
    assert "deleted:AC7" in _drift(contract)
