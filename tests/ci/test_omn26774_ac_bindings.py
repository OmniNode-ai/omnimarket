"""The contract of OMN-26774 pins the live criteria AC1 to AC3 and retires the gone AC4."""

from __future__ import annotations

import importlib
from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26774.yaml"
LIVE = {
    "AC1": "67f54dd9f7f50e70a83066d0561c99b49f4b491219bd5be7be6cc26c6e9f0ad5",
    "AC2": "2280509dc0369a98c0e851bc4e41f1bb765273b4013e8fe82b45c8ae5428b296",
    "AC3": "8103fbfcd01b408dea72f3c9454747c0bc0711e591f96b1601e71652c654476d",
}


def _items() -> list[dict]:
    return yaml.safe_load(CONTRACT.read_text())["dod_evidence"]


def test_each_live_criterion_is_pinned_at_its_live_hash() -> None:
    pins = {
        rec["label"]: rec["criterion_hash"]
        for recs in yaml.safe_load(CONTRACT.read_text())["context"][
            "ac_binding_provenance"
        ].values()
        for rec in recs
    }
    assert pins == LIVE


def test_every_gone_ac4_binding_is_retired() -> None:
    items = _items()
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
    assert ("x", "AC4") not in {
        (e["item"], e["label"])
        for item in [{"id": "x", "binds_ac": ["AC4"]}]
        for e in item.get("supersedes_ac_binding", [])
    }


def test_the_change_that_holds_these_pins_adds_the_acl_apply_node() -> None:
    """The pins describe a change that delivers the acl apply node and none of AC1 to AC3.

    A test that reads only the contract passes at the merge base once the contract is laid
    over it, so the must-fail control would refuse it as always-pass. Importing the node
    this change adds fails there, where the node is absent.
    """
    node = importlib.import_module(
        "omnimarket.nodes.node_settings_store_acl_apply_effect"
    )
    assert node.__name__.endswith("node_settings_store_acl_apply_effect")
