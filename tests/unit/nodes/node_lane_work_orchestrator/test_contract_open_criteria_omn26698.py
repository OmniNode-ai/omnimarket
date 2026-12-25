# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26698 contract: criteria this change does not deliver are pinned, naming the change that will.

The hosted receipt gate refuses a local_done_gate item that carries binds_ac
(OMN-22403), so a criterion this change cannot finish is pinned by a hosted item
that names the change delivering it, as contracts/OMN-26984.yaml does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_dod_verify.services.scoped_item_binding import (
    scoped_item_binding_violation,
)

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "OMN-26698.yaml"
OPEN = ("AC1", "AC2")
PIN_ITEM = "dod-omn26698-ac1-ac2-pinned"
# The changes that deliver the criteria this change does not.
DELIVERING = ("omnimarket#6942", "nine child")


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


def test_added_criteria_are_pinned_by_a_hosted_item_naming_the_delivering_change() -> (
    None
):
    data = _data()
    declared = {ac["id"] for req in data["requirements"] for ac in req["acceptance"]}
    assert declared == {"AC3"}
    pin = next(i for i in data["dod_evidence"] if i["id"] == PIN_ITEM)
    assert pin.get("execution_scope") != "local_done_gate"
    assert set(pin["binds_ac"]) == set(OPEN)
    for needle in DELIVERING:
        assert needle in pin["description"]
    assert "delivers" not in data
    assert "open_criteria" not in data.get("context", {})


def test_every_criterion_is_bound_by_a_hosted_item() -> None:
    data = _data()
    bound = {
        label
        for item in data["dod_evidence"]
        if item.get("execution_scope") != "local_done_gate"
        for label in item.get("binds_ac", [])
    }
    assert bound == {"AC1", "AC2", "AC3"}


def test_positive_control_a_bound_local_item_is_refused() -> None:
    item: dict[str, Any] = {"execution_scope": "local_done_gate", "binds_ac": ["AC1"]}
    assert scoped_item_binding_violation(item) is not None


def test_the_pins_ride_with_the_start_worker_host_defaults_they_ship_beside() -> None:
    """The pins live in the contract of the change that declares the pool snapshot default.

    The overlay example is source this change edits, so it is not overlaid onto the
    merge base: there it declares no pool_snapshot_path and this fails.
    """
    overlay = (
        CONTRACT.parents[1]
        / "src"
        / "omnimarket"
        / "nodes"
        / "node_lane_work_orchestrator"
        / "overlay.example.yaml"
    )
    loaded = yaml.safe_load(overlay.read_text())
    assert isinstance(loaded, dict)
    assert loaded["worker_start"]["pool_snapshot_path"].startswith("$OMNIBASE_PATH/")
