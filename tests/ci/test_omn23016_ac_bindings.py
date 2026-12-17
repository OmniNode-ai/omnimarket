"""The contract of OMN-23016 pins the live criteria AC1-AC3 it does not deliver."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts" / "OMN-23016.yaml"
# The live criteria of the ticket, by the change-control hash of their text.
LIVE = {
    "AC1": "c735b5c954778b69ff72c1492cf867f803e1f44ec3cfadec367a7de7c13ad546",
    "AC2": "8a554a04da812236f815dd365606a789c856119526575ad89e2caf34d14cf108",
    "AC3": "803eed70e77344494cc75c67b0b16ffb11f0674e922060d2aa6efbf39a7bb28f",
}
PIN_ITEM = "dod-omn23016-ac1-ac3-pinned"


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def test_each_live_criterion_is_pinned_at_its_live_hash() -> None:
    provenance = _contract()["context"]["ac_binding_provenance"][PIN_ITEM]
    pins = {rec["label"]: rec["criterion_hash"] for rec in provenance}
    assert pins == LIVE


def test_the_pin_item_binds_every_live_criterion_and_names_what_it_delivers() -> None:
    item = next(i for i in _contract()["dod_evidence"] if i["id"] == PIN_ITEM)
    assert set(item["binds_ac"]) == set(LIVE)
    assert "delivers none" in item["description"]


def test_the_pins_ride_with_the_verdict_node_this_change_ships() -> None:
    """At the merge base the verdict node does not exist, so this fails there."""
    node = ROOT / "src/omnimarket/nodes/node_frozen_repo_change_verdict_compute"
    assert (node / "contract.yaml").is_file()
