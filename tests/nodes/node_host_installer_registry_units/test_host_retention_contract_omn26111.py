# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-26111.yaml binds only what the hosted receipt gate can run.

AC2 (four live host runs) is a lab readback. The hosted gate runs a
local_done_gate item neither at the head nor at the merge base and refuses one
that binds a criterion, so AC2 is recorded as open and bound to nothing.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_dod_verify.services.scoped_item_binding import (
    scoped_item_binding_violation,
)

CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "OMN-26111.yaml"


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def test_no_local_done_gate_item_binds_a_criterion() -> None:
    for item in _contract()["dod_evidence"]:
        assert scoped_item_binding_violation(item) is None, item["id"]


def test_the_scoped_violation_rule_refuses_a_bound_scoped_item() -> None:
    # Positive control: the rule fires on a scoped item that binds a criterion.
    item = {"id": "x", "execution_scope": "local_done_gate", "binds_ac": ["AC2"]}
    assert scoped_item_binding_violation(item) is not None


def test_ac2_is_recorded_open_and_bound_to_nothing() -> None:
    data = _contract()
    declared = {ac["id"] for req in data["requirements"] for ac in req["acceptance"]}
    bound = {ac for item in data["dod_evidence"] for ac in item.get("binds_ac", [])}
    assert declared == {"AC1"}
    assert bound == {"AC1"}
    assert set(data["context"]["open_criteria"]) == {"AC2"}
