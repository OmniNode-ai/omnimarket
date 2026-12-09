"""The contract of OMN-26984 pins the live criteria AC1 and AC2 and retires the gone AC3."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26984.yaml"
# The live criteria of the ticket, by the change-control hash of their text.
LIVE = {
    "AC1": "e885ce06fe7b39bb0d3e94619a10623fcd1ccb3d040556e382e5f38f9d733be5",
    "AC2": "312b738f76c1d5e0a1400c4f81297d06ee08c057ea1ef24998cb737327e6ad3b",
}
DELIVERING_CHANGE = "change 945 of the paired-route repository"


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def test_each_live_criterion_is_pinned_at_its_live_hash() -> None:
    provenance = _contract()["context"]["ac_binding_provenance"]
    pins = {
        (item_id, rec["label"]): rec["criterion_hash"]
        for item_id, records in provenance.items()
        for rec in records
    }
    for label, digest in LIVE.items():
        assert digest in {h for (_, lab), h in pins.items() if lab == label}


def test_the_delivering_change_is_named_beside_the_pins() -> None:
    item = next(i for i in _contract()["dod_evidence"] if i["id"].endswith("pinned"))
    assert DELIVERING_CHANGE in item["description"]
    assert set(item["binds_ac"]) == set(LIVE)


def test_the_gone_ac3_binding_is_retired() -> None:
    items = _contract()["dod_evidence"]
    retired = {
        (e["item"], e["label"])
        for item in items
        for e in item.get("supersedes_ac_binding", [])
    }
    gone = {
        (item["id"], label)
        for item in items
        for label in item.get("binds_ac", [])
        if label not in LIVE
    }
    assert gone
    assert gone <= retired


def test_a_gone_binding_without_an_entry_is_found() -> None:
    items = [{"id": "x", "binds_ac": ["AC3"]}]
    retired = {
        (e["item"], e["label"])
        for item in items
        for e in item.get("supersedes_ac_binding", [])
    }
    assert ("x", "AC3") not in retired


def test_the_pins_ride_with_the_lock_floor_they_ship_beside() -> None:
    """The pins live in the contract of the change that lifts websockets to 17.4.

    At the merge base the lock still holds websockets 15.0.1, so this fails there.
    """
    import tomllib

    lock = tomllib.loads((CONTRACT.parents[1] / "uv.lock").read_text())
    versions = [p["version"] for p in lock["package"] if p["name"] == "websockets"]
    assert versions
    for version in versions:
        parts = [int(x) for x in version.split(".")[:3]]
        assert parts + [0] * (3 - len(parts)) >= [17, 4, 0]
