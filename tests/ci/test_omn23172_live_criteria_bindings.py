"""The contract of OMN-23172 claims no criterion the live ticket lacks or this change does not prove."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-23172.yaml"
LIVE_LABELS = {"AC1", "AC2", "AC6", "AC7"}
# The live AC1 and AC2 are proved by a change outside this repository (R2 inputs test and
# workflow_dispatch runs); this repository proves AC6 (the rendered R2 unit overlay roots) and AC7 (the ladder liveness clause).
PROVED_HERE: set[str] = {"AC6", "AC7"}


def _retirements(contract: dict) -> set[tuple[str, str]]:
    return {
        (entry["item"], entry["label"])
        for item in contract["dod_evidence"]
        for entry in item.get("supersedes_ac_binding", [])
    }


def _unretired_claims(contract: dict) -> list[tuple[str, str]]:
    retired = _retirements(contract)
    return [
        (item["id"], label)
        for item in contract["dod_evidence"]
        for label in item.get("binds_ac", [])
        if (item["id"], label) not in retired
    ]


def test_no_unretired_binding_claims_a_criterion_this_change_does_not_prove() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    for _item, label in _unretired_claims(contract):
        assert label in LIVE_LABELS & PROVED_HERE


def test_a_stale_binding_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["AC6"]}]}
    assert _unretired_claims(planted) == [("x", "AC6")]


def test_every_gone_or_unproved_binding_of_the_old_contract_is_retired() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    retired = _retirements(contract)
    for item, label in {
        ("dod-omn23172-ac1-chain", "AC1"),
        ("dod-omn23172-ac2-pool", "AC2"),
        ("dod-omn23172-store-document-drift", "AC3"),
        ("dod-omn23172-chain-tenant-keyless", "AC5"),
    }:
        assert (item, label) in retired


def test_ac6_is_bound_by_the_overlay_roots_item() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    bound = {
        label for item in contract["dod_evidence"] for label in item.get("binds_ac", [])
    }
    assert "AC6" in bound


def test_contract_declares_no_criterion_it_cannot_bind() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    declared = {
        a["id"] for r in contract["requirements"] for a in r.get("acceptance", [])
    }
    assert declared <= PROVED_HERE
