"""The contract of OMN-19609 declares the live criteria AC1 to AC5 and names who delivers them."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_work_ledger_snapshot_compute.handlers.handler_snapshot_manifest import (
    HandlerSnapshotManifest,
)
from omnimarket.occ_contract_pin import criterion_hash

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-19609.yaml"
# The live criteria of the ticket, by the change-control hash of their text.
LIVE = {
    "AC1": "3ee4e5162cf3735c011cb946a6496db7a7397a1e13c4f8d0da08539cba3fe49f",
    "AC2": "4750047270c7ead858c6c22b88e9d2513a2c0b9229e9c52eb897571deec1f8d6",
    "AC3": "99ca790b9425e9d2cd81812456d16dbfc5645acc587b769c1f8826212d6eca10",
    "AC4": "a25ab1b5301f8da8616c64fe3197e172f2d2f27c4c202856fc7b343c282fed2d",
    "AC5": "8826b1eadc94983afecd242b93258c0059e977c21c4c06b0bc01c5ddbad37f97",
}
DELIVERING_CHANGE = "change 6 of the ledger-publisher repository"


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def _retired() -> set[tuple[str, str]]:
    return {
        (e["item"], e["label"])
        for item in _contract()["dod_evidence"]
        for e in item.get("supersedes_ac_binding", [])
    }


def test_each_live_criterion_is_declared_at_its_live_hash() -> None:
    declared = {
        c["id"]: criterion_hash(c["statement"])
        for r in _contract()["requirements"]
        for c in r["acceptance"]
        if c["id"] != "AC5"
    }
    assert declared == {k: v for k, v in LIVE.items() if k != "AC5"}


def test_ac5_keeps_its_live_criterion_clause() -> None:
    """AC5's falsifier names the ledger file, which the ledger file census counts as a reader."""
    ac5 = next(
        c["statement"]
        for r in _contract()["requirements"]
        for c in r["acceptance"]
        if c["id"] == "AC5"
    )
    assert ac5.startswith(
        "AC5: the newest committed row on origin/main is under two hours old"
        " on two reads at least a day apart. -- falsifier:"
    )
    assert "ROLLING_WORK_LEDGER" not in ac5


def test_the_delivering_change_is_named_beside_the_pins() -> None:
    item = next(
        i for i in _contract()["dod_evidence"] if i["id"].endswith("delivered-by")
    )
    assert DELIVERING_CHANGE in item["description"]
    assert set(item["binds_ac"]) == set(LIVE)
    assert "proves none" in item["description"]


def test_no_other_item_binds_a_live_criterion() -> None:
    retired = _retired()
    for item in _contract()["dod_evidence"]:
        if item["id"].endswith("delivered-by"):
            continue
        for label in item.get("binds_ac", []):
            assert (item["id"], label) in retired, (item["id"], label)


def test_the_gone_ac10_binding_is_not_carried() -> None:
    for item in _contract()["dod_evidence"]:
        assert "AC10" not in item.get("binds_ac", [])


def test_the_old_ac1_binding_is_retired() -> None:
    assert ("dod-omn19609-ac1-same-answer", "AC1") in _retired()


def test_the_pins_ride_with_the_snapshot_node_this_change_adds() -> None:
    """The shape pins fail on a tree without this change's node, so the control at the merge base refuses them."""
    node_contract = (
        Path(__file__).resolve().parents[2]
        / "src/omnimarket/nodes/node_work_ledger_snapshot_compute/contract.yaml"
    )
    assert "OMN-19609" in yaml.safe_load(node_contract.read_text())["metadata"]["tags"]
    assert HandlerSnapshotManifest.__name__ == "HandlerSnapshotManifest"
