"""The contract of OMN-26925 pins the live criteria AC1-AC3 it does not deliver."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts" / "OMN-26925.yaml"
# The live criteria of the ticket, by the change-control hash of their text.
LIVE = {
    "AC1": "f3d7777df72b0c566830b903113f100f72264fb14bf77e58fe880ed14eef5dd5",
    "AC2": "702664c341da52bdc5d5e2f540cf0af320360d5fe78a7dd6a33197f5f7f371b9",
    "AC3": "47d476c60e06bf2724b73047d0276c027b8807c8962601aa110162c5897f8b33",
}
PIN_ITEM = "dod-omn26925-ac1-ac3-pinned"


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


def test_the_pins_ride_with_the_alarm_slice_this_change_ships() -> None:
    """The pins live in the contract of the change that adds the live depth reader.

    At the merge base the reader module does not exist, so this fails there.
    """
    reader = (
        ROOT / "src/omnimarket/nodes/node_lab_alarm/adapters/capture_queue_depth.py"
    )
    assert reader.is_file()
