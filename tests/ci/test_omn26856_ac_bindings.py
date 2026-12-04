"""The contract of OMN-26856 pins the live criteria AC1 and AC2 and retires the gone AC3."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26856.yaml"
LIVE_HASHES = {
    "AC1": "96ee58c348775e85d73b6f9725bcdaa4375c42a2d9f1500adafdd2840ebd3e0d",
    "AC2": "fae186e0929e4e9fb86a2c9c1e2c5f5aeea555113cb264f643714c693a6cfdf1",
}


def _items(contract: dict) -> list[dict]:
    return list(contract["dod_evidence"])


def _pins(contract: dict) -> dict[str, str]:
    return {
        rec["label"]: rec["criterion_hash"]
        for item in _items(contract)
        for rec in item.get("ac_bindings", [])
    }


def _unretired_gone_bindings(contract: dict) -> list[tuple[str, str]]:
    retired = {
        (e["item"], e["label"])
        for item in _items(contract)
        for e in item.get("supersedes_ac_binding", [])
    }
    return [
        (item["id"], label)
        for item in _items(contract)
        for label in sorted(set(item.get("binds_ac", [])) - set(LIVE_HASHES))
        if (item["id"], label) not in retired
    ]


def test_each_live_criterion_has_a_binding_at_its_live_hash() -> None:
    assert _pins(yaml.safe_load(CONTRACT.read_text())) == LIVE_HASHES


def test_each_binding_record_names_who_proposed_and_accepted() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    records = [r for i in _items(contract) for r in i.get("ac_bindings", [])]
    assert records
    for rec in records:
        assert rec["proposed_by"], rec
        assert rec["accepted_by"], rec


def test_no_binding_is_accepted_by_the_lane_that_proposed_it() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    records = [r for i in _items(contract) for r in i.get("ac_bindings", [])]
    assert [r for r in records if r["accepted_by"] == r["proposed_by"]] == []


def test_the_gone_criterion_binding_is_retired() -> None:
    assert _unretired_gone_bindings(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_gone_binding_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["AC3"]}]}
    assert _unretired_gone_bindings(planted) == [("x", "AC3")]
