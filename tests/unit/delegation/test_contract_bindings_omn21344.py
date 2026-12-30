"""OMN-21344 contract bindings: AC1 and AC2 stay bound, the AC3 ones are retired."""

from pathlib import Path

import yaml

_CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "OMN-21344.yaml"


def _items() -> dict[str, dict]:
    data = yaml.safe_load(_CONTRACT.read_text())
    return {item["id"]: item for item in data["dod_evidence"]}


def test_ac1_and_ac2_are_delivered_and_bound() -> None:
    data = yaml.safe_load(_CONTRACT.read_text())
    assert data["delivers"] == ["AC1", "AC2"]
    assert _items()["dod-omn21344-ac1-overlay-600s"]["binds_ac"] == ["AC1"]
    item = _items()["dod-omn21344-ac2-terminal-budget-source"]
    assert item["binds_ac"] == ["AC2"]


def test_ac3_bindings_are_retired() -> None:
    items = _items()
    retired = {
        (s["item"], s["label"])
        for s in items["dod-omn21344-criteria-reaccept"]["supersedes_ac_binding"]
    }
    assert retired == {
        ("dod-omn21344-short-summarization-fast-rung", "AC3"),
        ("dod-omn21344-code-budget-settable-in-store", "AC3"),
    }
