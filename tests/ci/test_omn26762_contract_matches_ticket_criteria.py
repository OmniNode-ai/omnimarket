# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26762: the contract binds the criteria its ticket carries, by item.

The ticket carries AC1 to AC7. This change delivers AC1, AC2, AC5, AC6 and AC7;
AC3 (a dev-lane run) and AC4 (the session tick) are live readings it does not
deliver, so they are declared but bound to no hosted item.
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

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26762.yaml"
TICKET_LABELS = ("AC1", "AC2", "AC3", "AC4", "AC5", "AC6", "AC7")
BOUND_LABELS = ("AC1", "AC2", "AC5", "AC6", "AC7")


def _ticket_body(contract: dict[str, object]) -> str:
    """The ticket's criteria block, built from the contract's own statements."""
    requirements = contract["requirements"]
    assert isinstance(requirements, list)
    lines = [
        f"- [ ] {ac['statement']}\n" for req in requirements for ac in req["acceptance"]
    ]
    return "## Acceptance criteria\n\n" + "".join(lines)


def _drift(contract: dict[str, object]) -> list[str]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    pins = extract_criteria_pins(contract, items)
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-26762", _ticket_body(contract))
    return [d.summary() for d in drift]


def test_requirements_declare_exactly_the_ticket_labels() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    declared = [
        ac["id"] for req in contract["requirements"] for ac in req["acceptance"]
    ]
    assert sorted(declared) == sorted(TICKET_LABELS)


def test_every_delivered_label_has_a_bound_item() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    bound = {
        label
        for item in contract["dod_evidence"]
        for label in item.get("binds_ac") or []
    }
    assert set(BOUND_LABELS) <= bound


def test_no_item_binds_a_label_the_ticket_lacks() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    bound = {
        label
        for item in contract["dod_evidence"]
        for label in item.get("binds_ac") or []
    }
    assert bound <= set(TICKET_LABELS)


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _drift(contract) == []


def test_seeded_control_a_stray_label_is_read_as_drift() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    contract["dod_evidence"][0]["binds_ac"] = ["AC1", "AC9"]
    assert any("AC9" in line for line in _drift(contract))
