"""The contract of OMN-26856 pins the live criteria AC1 and AC2 and retires the gone AC3."""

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


def _bound_by_hosted_test(contract: dict) -> set[str]:
    return {
        label
        for item in _items(contract)
        if item.get("execution_scope") != "local_done_gate"
        and all(c["check_type"] == "test_passes" for c in item["checks"])
        for label in item.get("binds_ac", [])
    }


def test_each_live_criterion_is_bound_by_a_hosted_shape_test() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _bound_by_hosted_test(contract) >= LIVE_LABELS


def test_local_done_gate_items_bind_no_criterion_and_carry_no_self_accepted_pin() -> (
    None
):
    contract = yaml.safe_load(CONTRACT.read_text())
    for item in _items(contract):
        if item.get("execution_scope") == "local_done_gate":
            assert not item.get("binds_ac"), item["id"]
            assert not item.get("ac_bindings"), item["id"]


def test_the_gone_criterion_binding_is_retired() -> None:
    assert _unretired_gone_bindings(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_gone_binding_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["AC3"]}]}
    assert _unretired_gone_bindings(planted) == [("x", "AC3")]
