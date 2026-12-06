"""The contract of OMN-26220 carries the live criteria AC1 to AC5, each bound by a hosted test."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26220.yaml"
LIVE_LABELS = {"AC1", "AC2", "AC3", "AC4", "AC5"}


def _items(contract: dict) -> list[dict]:
    return list(contract["dod_evidence"])


def _carried_labels(contract: dict) -> set[str]:
    return {
        a["id"] for req in contract["requirements"] for a in req.get("acceptance", [])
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
        for label in sorted(set(item.get("binds_ac", [])) - LIVE_LABELS)
        if (item["id"], label) not in retired
    ]


def _bound_by_hosted_test(contract: dict) -> set[str]:
    return {
        label
        for item in _items(contract)
        if item.get("execution_scope") != "local_done_gate"
        and all(c["check_type"] == "test_passes" for c in item["checks"])
        for label in item.get("binds_ac", [])
    }


def test_contract_carries_every_live_criterion() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _carried_labels(contract) >= LIVE_LABELS


def test_each_live_criterion_is_bound_by_a_hosted_shape_test() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _bound_by_hosted_test(contract) >= LIVE_LABELS


def test_local_done_gate_items_bind_no_criterion() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    for item in _items(contract):
        if item.get("execution_scope") == "local_done_gate":
            assert not item.get("binds_ac"), item["id"]


def test_a_gone_criterion_binding_is_retired() -> None:
    assert _unretired_gone_bindings(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_gone_binding_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["DoD1"]}]}
    assert _unretired_gone_bindings(planted) == [("x", "DoD1")]
