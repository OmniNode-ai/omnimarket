"""OMN-21344 contract bindings: AC2 stays bound and the AC3 bindings are retired."""

from pathlib import Path

import yaml

_CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "OMN-21344.yaml"


def _items() -> dict[str, dict]:
    data = yaml.safe_load(_CONTRACT.read_text())
    return {item["id"]: item for item in data["dod_evidence"]}


def test_ac2_is_delivered_and_bound() -> None:
    data = yaml.safe_load(_CONTRACT.read_text())
    assert data["delivers"] == ["AC2"]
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
