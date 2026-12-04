"""The contract of OMN-19998 retires every binding of a criterion the ticket no longer carries."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-19998.yaml"
LIVE_LABELS = {"AC1", "AC2", "AC3"}


def _retirements(contract: dict) -> list[dict]:
    return [
        entry
        for item in contract["dod_evidence"]
        for entry in item.get("supersedes_ac_binding", [])
    ]


def _own_item_labels(contract: dict) -> dict[str, set[str]]:
    return {
        item["id"]: set(item.get("binds_ac", [])) for item in contract["dod_evidence"]
    }


def _unretired_own_bindings(contract: dict) -> list[tuple[str, str]]:
    retired = {(e["item"], e["label"]) for e in _retirements(contract)}
    return [
        (item_id, label)
        for item_id, labels in _own_item_labels(contract).items()
        for label in sorted(labels - LIVE_LABELS)
        if (item_id, label) not in retired
    ]


def test_every_own_binding_of_a_gone_criterion_is_retired() -> None:
    assert _unretired_own_bindings(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_binding_to_a_gone_criterion_without_an_entry_is_found() -> None:
    planted = {"dod_evidence": [{"id": "x", "binds_ac": ["AC150"]}]}
    assert _unretired_own_bindings(planted) == [("x", "AC150")]


def test_the_live_criteria_stay_bound() -> None:
    labels = set().union(
        *_own_item_labels(yaml.safe_load(CONTRACT.read_text())).values()
    )
    assert labels >= LIVE_LABELS


def test_every_entry_names_a_gone_criterion_and_a_known_item() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    own = _own_item_labels(contract)
    entries = _retirements(contract)
    assert entries
    for entry in entries:
        assert entry["label"] not in LIVE_LABELS, entry
        assert entry["reason_kind"] == "no_longer_applicable", entry
        assert entry["label"] in own.get(entry["item"], set()), entry
