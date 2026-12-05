"""The contract of OMN-26856 retires every binding of a criterion the ticket no longer carries."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26856.yaml"
LIVE_LABELS = {"AC1", "AC2"}


def _items(contract: dict) -> list[dict]:
    return list(contract["dod_evidence"])


def _unretired_gone_bindings(contract: dict) -> list[tuple[str, str]]:
    retired = {
        (e["item"], e["label"])
        for item in _items(contract)
        for e in item.get("supersedes_ac_binding", [])
    }
    return [
        (item["id"], label)
        for item in _items(contract)
        for label in sorted(set(item.get("binds_ac", [])) - LIVE_LABELS)
        if (item["id"], label) not in retired
    ]


def test_each_live_criterion_is_bound_by_an_evidence_item() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    bound = {label for item in _items(contract) for label in item.get("binds_ac", [])}
    assert bound >= LIVE_LABELS


def test_no_item_carries_a_hash_pin_record() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert [i["id"] for i in _items(contract) if "ac_bindings" in i] == []


def test_the_gone_criterion_binding_is_retired() -> None:
    assert _unretired_gone_bindings(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_gone_binding_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["AC3"]}]}
    assert _unretired_gone_bindings(planted) == [("x", "AC3")]
