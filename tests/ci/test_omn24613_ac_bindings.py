# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24613: the contract binds the criteria its ticket carries, AC1 to AC3, and no others."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24613.yaml"
TICKET_LABELS = ("AC1", "AC2", "AC3")


def _load() -> dict[str, object]:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(contract, dict)
    return contract


def _ticket_body(contract: dict[str, object]) -> str:
    declared = [
        ac
        for req in contract["requirements"]
        for ac in req["acceptance"]  # type: ignore[index, union-attr]
    ]
    return "## Acceptance criteria\n\n" + "".join(
        f"- [ ] {ac['statement']}\n" for ac in declared
    )


def _drift(contract: dict[str, object], body: str) -> list[str]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    pins = extract_criteria_pins(contract, items)
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-24613", body)
    return [d.summary() for d in drift]


def test_requirements_declare_exactly_the_ticket_labels() -> None:
    contract = _load()
    declared = [
        ac["id"]
        for req in contract["requirements"]
        for ac in req["acceptance"]  # type: ignore[index, union-attr]
    ]
    assert sorted(declared) == sorted(TICKET_LABELS)


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    contract = _load()
    assert _drift(contract, _ticket_body(contract)) == []


def test_every_ticket_label_has_a_bound_item() -> None:
    contract = _load()
    bound = {
        label
        for item in contract["dod_evidence"]  # type: ignore[union-attr]
        for label in item.get("binds_ac") or []
    }
    assert set(TICKET_LABELS) <= bound


def test_seeded_control_a_stray_label_is_read_as_drift() -> None:
    contract = _load()
    body = _ticket_body(contract)
    contract["dod_evidence"][0]["binds_ac"] = ["AC1", "AC9"]  # type: ignore[index]
    assert _drift(contract, body) != []
