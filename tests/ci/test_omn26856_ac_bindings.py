"""The contract of OMN-26856 states the live criteria AC1 and AC2 verbatim and retires the gone AC3."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.occ_contract_pin import criterion_hash

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26856.yaml"
LIVE_HASHES = {
    "AC1": "96ee58c348775e85d73b6f9725bcdaa4375c42a2d9f1500adafdd2840ebd3e0d",
    "AC2": "fae186e0929e4e9fb86a2c9c1e2c5f5aeea555113cb264f643714c693a6cfdf1",
}


def _items(contract: dict) -> list[dict]:
    return list(contract["dod_evidence"])


def _stated_hashes(contract: dict) -> dict[str, str]:
    return {
        ac["id"]: criterion_hash(ac["statement"])
        for requirement in contract["requirements"]
        for ac in requirement["acceptance"]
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


def test_each_live_criterion_is_stated_at_its_live_hash() -> None:
    assert _stated_hashes(yaml.safe_load(CONTRACT.read_text())) == LIVE_HASHES


def test_a_reworded_criterion_is_found() -> None:
    planted = {
        "requirements": [{"acceptance": [{"id": "AC1", "statement": "AC1: reworded"}]}]
    }
    assert _stated_hashes(planted)["AC1"] != LIVE_HASHES["AC1"]


def test_no_item_carries_ac_bindings_or_an_empty_binds_ac() -> None:
    for item in _items(yaml.safe_load(CONTRACT.read_text())):
        assert "ac_bindings" not in item, item["id"]
        assert item.get("binds_ac", ["x"]) != [], item["id"]


def test_each_live_criterion_is_bound_by_a_test_passes_item() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    for label in LIVE_HASHES:
        assert any(
            label in item.get("binds_ac", [])
            and any(c["check_type"] == "test_passes" for c in item["checks"])
            for item in _items(contract)
        ), label


def test_the_gone_criterion_binding_is_retired() -> None:
    assert _unretired_gone_bindings(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_gone_binding_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["AC3"]}]}
    assert _unretired_gone_bindings(planted) == [("x", "AC3")]
