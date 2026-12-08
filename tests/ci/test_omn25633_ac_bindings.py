# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25633: AC2 to AC5 are pinned by an item the hosted verifier can run.

This change delivers the Codex model node (AC1). AC2 and AC3 are delivered in
the paired plugin change, AC4 and AC5 are read from the ledger and the pull
requests, so their falsifiers are local_done_gate items left unbound; one
hosted item pins the four criteria at their live hash so the criteria-drift
check sees every live criterion bound. It proves no delivery.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25633.yaml"
LIVE = {
    "AC2": "38230762cebcb4d5f048572f2ba1e4057d586c6d696d98faac616ed228c12649",
    "AC3": "0c625da7506ca5b830891486b5b216562ab393c2f22a3f65c954a43800c30232",
    "AC4": "539ef3fdb602fc09815904f753712c2e367b082f54bcc361207b3066e44170c5",
    "AC5": "2faebbc6ccdabaa7c7b39f447a097f0bf11b36b8962673e00b2146792ce17b2d",
}


def _contract() -> dict[str, Any]:
    data = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(data, dict)
    return data


def test_each_pinned_criterion_is_pinned_at_its_live_hash() -> None:
    provenance = _contract()["context"]["ac_binding_provenance"]
    pins = {
        rec["label"]: rec["criterion_hash"]
        for records in provenance.values()
        for rec in records
    }
    assert pins == LIVE


def test_the_pin_item_records_an_ac_binding_per_criterion_at_its_live_hash() -> None:
    records = _contract()["context"]["ac_binding_provenance"][
        "dod-omn25633-ac2-ac5-pinned"
    ]
    assert {r["label"]: r["criterion_hash"] for r in records} == LIVE
    assert all(r["accepted_by"] and r["accepted_at"] for r in records)


def test_the_pin_item_is_hosted_and_binds_ac2_to_ac5() -> None:
    item = next(
        i
        for i in _contract()["dod_evidence"]
        if i["id"] == "dod-omn25633-ac2-ac5-pinned"
    )
    assert set(item["binds_ac"]) == set(LIVE)
    assert item.get("execution_scope") != "local_done_gate"


def test_no_local_done_gate_item_binds_a_criterion() -> None:
    for item in _contract()["dod_evidence"]:
        if item.get("execution_scope") == "local_done_gate":
            assert not item.get("binds_ac"), item["id"]


def test_the_codex_node_request_carries_the_typed_scope_and_round_fields() -> None:
    """The control: absent on the merge base, so the bound check fails there."""
    from omnimarket.nodes.node_codex_model_compute.models import model_codex_model

    request = next(
        v
        for k, v in vars(model_codex_model).items()
        if k.endswith("Request") and hasattr(v, "model_fields")
    )
    assert {"security_scope", "round_count"} <= set(request.model_fields)
