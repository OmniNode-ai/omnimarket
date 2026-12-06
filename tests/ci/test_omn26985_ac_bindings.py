"""The contract of OMN-26985 pins the live criteria AC1 and AC2 and retires the gone AC3."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26985.yaml"
LIVE_LABELS = {"AC1", "AC2"}
# The live criterion lines name a sibling private repository, which the public-repo
# hygiene gate refuses in this tree, so the contract carries each criterion's id and its
# opening words and the pin itself is the hash on the ticket side.
LIVE_OPENINGS = {
    "AC1": "AC1: a brief that holds a pasted criterion line as a blockquote gives no problem",
    "AC2": "AC2: a refusal on a line that starts with > says it is quoted ticket text",
}


def _items(contract: dict) -> list[dict]:
    return list(contract["dod_evidence"])


def _acceptance(contract: dict) -> dict[str, str]:
    return {
        a["id"]: a["statement"]
        for req in contract["requirements"]
        for a in req["acceptance"]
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


def test_contract_claims_exactly_the_live_criteria() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    claimed = _acceptance(contract)
    assert set(claimed) == LIVE_LABELS
    for label, opening in LIVE_OPENINGS.items():
        assert claimed[label].startswith(opening), label


def test_each_live_criterion_is_bound_by_a_hosted_shape_test() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _bound_by_hosted_test(contract) >= LIVE_LABELS


def test_the_gone_criterion_binding_is_retired() -> None:
    assert _unretired_gone_bindings(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_gone_binding_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["AC3"]}]}
    assert _unretired_gone_bindings(planted) == [("x", "AC3")]
