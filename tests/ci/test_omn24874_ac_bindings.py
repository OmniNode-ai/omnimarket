"""The contract of OMN-24874 binds every live criterion of its ticket and pins AC2 to AC5 at their live hash."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.occ_contract_pin import contract_pin_hashes

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24874.yaml"
# The live criteria AC2 to AC5 of the ticket, by the change-control hash of their text.
LIVE = {
    "AC2": "765ce5a9ceac995956db181f3ce19ef3d37fec1d42b5b2fb0c8b474700c127ea",
    "AC3": "8b63864798a2fdafeb9f0dae815ea9101cd0dfe98fce468229d7a83f58222857",
    "AC4": "a37f9328f5876e5b88f44e3d32317d5c4e770238ae108c2f7bb458fc6a9363f4",
    "AC5": "5400c9d6d60dd8c33847d1a81767ba88ae663a212365449f8ac5ea46184b3d31",
}
PINNED = "dod-omn24874-ac3-ac4-ac5-pinned"
RESPONDERS = "dod-omn24874-scenarios-wait-for-responders"
READINGS = {
    "AC3": "dod-omn24874-ac3-running-revision",
    "AC4": "dod-omn24874-ac4-alarm-ledger-row",
    "AC5": "dod-omn24874-ac5-clean-verdict-row",
}


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def _items() -> dict[str, dict]:
    return {i["id"]: i for i in _contract()["dod_evidence"]}


def test_every_live_criterion_is_declared_with_its_live_text() -> None:
    declared = {
        a["id"]: a["statement"]
        for r in _contract()["requirements"]
        for a in r["acceptance"]
    }
    assert set(declared) == {"AC1", *LIVE}
    description = "## Acceptance criteria\n\n" + "\n".join(
        f"- [ ] {declared[label]}" for label in sorted(declared)
    )
    hashes = contract_pin_hashes(description)
    for label, digest in LIVE.items():
        assert hashes[label] == digest


def test_each_live_criterion_is_pinned_at_its_live_hash_on_the_item_that_binds_it() -> (
    None
):
    provenance = _contract()["context"]["ac_binding_provenance"]
    items = _items()
    for item_id, records in provenance.items():
        for record in records:
            assert record["criterion_hash"] == LIVE[record["label"]]
            assert record["label"] in items[item_id]["binds_ac"]
    pinned = {rec["label"] for records in provenance.values() for rec in records}
    assert pinned == set(LIVE)


def test_no_live_criterion_is_left_unbound() -> None:
    bound = {
        label for item in _items().values() for label in item.get("binds_ac") or []
    }
    assert bound == {"AC1", *LIVE}


def test_ac2_rides_the_hosted_test_that_goes_red_without_the_responder_wait() -> None:
    item = _items()[RESPONDERS]
    assert "AC2" in item["binds_ac"]
    command = item["checks"][0]["check_value"]
    assert "test_dev_readiness.py" in command
    assert "test_responder_presence.py" in command


def test_the_pin_item_names_each_local_reading_and_claims_no_proof() -> None:
    items = _items()
    pin = items[PINNED]
    assert set(pin["binds_ac"]) == {"AC3", "AC4", "AC5"}
    assert "it is not proof" in pin["description"]
    for label, reading in READINGS.items():
        assert reading in pin["description"], label
        assert items[reading]["execution_scope"] == "local_done_gate"
        assert not items[reading].get("binds_ac")


def test_the_pins_ride_a_change_that_ships_the_responder_probe() -> None:
    """The pins are bookkeeping; this ties the pin item to the product code of this change.

    It fails where the responder probe the scheduled runs wait on does not exist.
    """
    from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers import (
        adapter_r8_bus_request,
    )

    assert callable(adapter_r8_bus_request.build_responder_probe)
