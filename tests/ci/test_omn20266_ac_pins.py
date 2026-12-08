"""The contract of OMN-20266 pins the live criteria AC1 to AC3 beside the change that delivers them."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-20266.yaml"
LIVE = ("AC1", "AC2", "AC3")
DELIVERING_CHANGE = "lab plugin repository"
SETTING_NODE_CONTRACT = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_overlay_setting_set_effect"
    / "contract.yaml"
)
OWN_SETTING = "secret_store.references"


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def _pin() -> dict:
    return next(i for i in _contract()["dod_evidence"] if i["id"].endswith("pinned"))


def test_every_live_criterion_is_bound_by_the_pin() -> None:
    assert set(_pin()["binds_ac"]) == set(LIVE)


def test_the_contract_carries_each_live_criterion() -> None:
    labels = {
        ac["id"] for req in _contract()["requirements"] for ac in req["acceptance"]
    }
    assert set(LIVE) <= labels


def test_the_delivering_change_is_named_beside_the_pin() -> None:
    assert DELIVERING_CHANGE in _pin()["description"]


def test_no_live_criterion_is_left_to_an_unrunnable_local_item() -> None:
    items = _contract()["dod_evidence"]
    local_bound = [
        i["id"]
        for i in items
        if i.get("execution_scope") == "local_done_gate" and i.get("binds_ac")
    ]
    assert local_bound == []


def test_the_pin_sits_beside_the_setting_this_change_adds() -> None:
    """The pin names the change's own setting, and the setting is declared at the head.

    Reads the product contract, not the evidence contract, so the check fails where the
    setting is not declared (the merge base) and passes only beside this change.
    """
    declared = {
        row["key"]
        for row in yaml.safe_load(SETTING_NODE_CONTRACT.read_text())[
            "settable_settings"
        ]
    }
    assert OWN_SETTING in declared
    assert OWN_SETTING in _pin()["description"]
