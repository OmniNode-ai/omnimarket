"""The contract of OMN-19609 pins the live criteria AC2 to AC5, which another change delivers."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-19609.yaml"
# The live criteria of the ticket this change does not deliver, by change-control hash.
LIVE = {
    "AC2": "4750047270c7ead858c6c22b88e9d2513a2c0b9229e9c52eb897571deec1f8d6",
    "AC3": "99ca790b9425e9d2cd81812456d16dbfc5645acc587b769c1f8826212d6eca10",
    "AC4": "a25ab1b5301f8da8616c64fe3197e172f2d2f27c4c202856fc7b343c282fed2d",
    "AC5": "8826b1eadc94983afecd242b93258c0059e977c21c4c06b0bc01c5ddbad37f97",
}


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def test_each_live_criterion_is_pinned_at_its_live_hash() -> None:
    provenance = _contract()["context"]["ac_binding_provenance"]
    pins = {
        rec["label"]: rec["criterion_hash"]
        for records in provenance.values()
        for rec in records
    }
    for label, digest in LIVE.items():
        assert pins.get(label) == digest


def test_each_pin_item_binds_its_criterion_and_names_the_deliverer() -> None:
    items = {i["id"]: i for i in _contract()["dod_evidence"]}
    for label in LIVE:
        item = items[f"dod-omn19609-{label.lower()}-pinned"]
        assert item["binds_ac"] == [label]
        assert (
            "ledger-publish" in item["description"]
            or "ledger_publish" in item["description"]
        )


def test_the_judge_item_retires_the_gone_ac6() -> None:
    item = next(
        i for i in _contract()["dod_evidence"] if i["id"] == "dod-omn19609-ac2-pinned"
    )
    (entry,) = item["supersedes_ac_binding"]
    assert entry["label"] == "AC6"
    assert entry["item"] != item["id"]
