# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26698 contract: open epic criteria are recorded, not bound to local gate items.

The hosted receipt gate refuses a local_done_gate item that carries binds_ac
(OMN-22403), so a criterion this change cannot finish is recorded under
context.open_criteria and bound to nothing, as in contracts/OMN-25284.yaml.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_dod_verify.services.scoped_item_binding import (
    scoped_item_binding_violation,
)

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "OMN-26698.yaml"
OPEN = ("AC1",)


def _data() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_no_local_done_gate_item_binds_a_criterion() -> None:
    refused = [
        item["id"]
        for item in _data()["dod_evidence"]
        if scoped_item_binding_violation(item) is not None
    ]
    assert refused == []


def test_open_criteria_are_recorded_and_not_declared() -> None:
    data = _data()
    declared = {ac["id"] for req in data["requirements"] for ac in req["acceptance"]}
    assert declared == {"AC2", "AC3"}
    assert sorted(data["context"]["open_criteria"]) == list(OPEN)
    for label, text in data["context"]["open_criteria"].items():
        assert text.startswith(f"{label}: ")
        assert "falsifier:" in text


def test_every_declared_criterion_is_bound_by_a_hosted_item() -> None:
    data = _data()
    bound = {
        label
        for item in data["dod_evidence"]
        if item.get("execution_scope") != "local_done_gate"
        for label in item.get("binds_ac", [])
    }
    assert bound == {"AC2", "AC3"}


def test_positive_control_a_bound_local_item_is_refused() -> None:
    item: dict[str, Any] = {"execution_scope": "local_done_gate", "binds_ac": ["AC1"]}
    assert scoped_item_binding_violation(item) is not None
