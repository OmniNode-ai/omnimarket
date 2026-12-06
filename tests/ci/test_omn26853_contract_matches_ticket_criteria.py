# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26853: the contract binds the criteria its ticket carries, AC1, AC2 and AC3, by item."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26853.yaml"
TICKET_LABELS = ("AC1", "AC2", "AC3")
TICKET_BODY = "## Acceptance criteria\n\n" + "".join(
    f"- [ ] {label}: criterion text -- falsifier: recorded\n" for label in TICKET_LABELS
)


def _drift(contract: dict[str, object]) -> list[str]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    pins = extract_criteria_pins(contract, items)
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-26853", TICKET_BODY)
    return [d.summary() for d in drift]


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _drift(contract) == []


def test_requirements_declare_exactly_the_ticket_labels() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    declared = [
        ac["id"] for req in contract["requirements"] for ac in req["acceptance"]
    ]
    assert sorted(declared) == sorted(TICKET_LABELS)


def test_every_ticket_label_has_a_bound_item() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    bound = {
        label
        for item in contract["dod_evidence"]
        for label in item.get("binds_ac") or []
    }
    bound |= {
        entry["label"]
        for item in contract["dod_evidence"]
        for entry in item.get("delivered_by") or []
    }
    assert set(TICKET_LABELS) <= bound


def test_no_local_done_gate_item_binds_a_criterion_through_binds_ac() -> None:
    # repo-evidence / dod-verify base_control runs every binds_ac item at the merge
    # base on a hosted runner, which never runs a local_done_gate item: such a bound
    # item is "the control could not run" and fails the job (head e90fd39a9faa).
    contract = yaml.safe_load(CONTRACT.read_text())
    offenders = [
        item["id"]
        for item in contract["dod_evidence"]
        if item.get("execution_scope") == "local_done_gate" and item.get("binds_ac")
    ]
    assert offenders == []


def test_seeded_control_a_stray_label_is_read_as_drift() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    contract["dod_evidence"][0]["binds_ac"] = ["AC1", "AC9"]
    assert any("AC9" in line for line in _drift(contract))
