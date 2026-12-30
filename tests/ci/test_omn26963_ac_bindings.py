# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26963: AC2 and AC3 are pinned by an item the hosted verifier can run.

The hosted repo-evidence check controls every bound item at the merge base and
refuses one that cannot run there. AC2 and AC3 are read on a lab host or in
another clone, so their falsifiers are local_done_gate items and are left
unbound; one hosted item pins both criteria at their live hash, so the
criteria-drift check sees every live criterion bound. It proves no delivery.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26963.yaml"
LIVE = {
    "AC2": "9d627582ff2894adbbf577039b7fffb219a551aeedbe17ff591684c769cbf192",
    "AC3": "244f630987f7339212ae602b2b152d6dc26524388ea46912d3fce44c85b219f0",
}


def _contract() -> dict[str, Any]:
    data = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(data, dict)
    return data


def test_each_live_criterion_is_pinned_at_its_live_hash() -> None:
    provenance = _contract()["context"]["ac_binding_provenance"]
    pins = {
        rec["label"]: rec["criterion_hash"]
        for records in provenance.values()
        for rec in records
    }
    for label, digest in LIVE.items():
        assert pins[label] == digest


def test_the_pin_item_is_hosted_and_binds_ac2_and_ac3() -> None:
    item = next(
        i
        for i in _contract()["dod_evidence"]
        if i["id"] == "dod-omn26963-ac2-ac3-pinned"
    )
    assert set(item["binds_ac"]) == set(LIVE)
    assert item.get("execution_scope") != "local_done_gate"


def test_no_local_done_gate_item_binds_a_criterion() -> None:
    for item in _contract()["dod_evidence"]:
        if item.get("execution_scope") == "local_done_gate":
            assert not item.get("binds_ac"), item["id"]


def test_the_lab_falsifiers_of_ac2_and_ac3_are_kept_as_local_items() -> None:
    ids = {
        i["id"]
        for i in _contract()["dod_evidence"]
        if i.get("execution_scope") == "local_done_gate"
    }
    assert {
        "dod-omn26963-ac2-five-readings",
        "dod-omn26963-ac3-workflows-removed",
    } <= ids


def test_the_pins_ride_with_the_c16_trigger_node_they_ship_beside() -> None:
    """The pins live in the contract of the change that adds the C16 trigger node.

    At the merge base the node directory does not exist, so this fails there.
    """
    node = (
        CONTRACT.parents[1]
        / "src"
        / "omnimarket"
        / "nodes"
        / "node_c16_check_trigger_effect"
        / "contract.yaml"
    )
    assert node.is_file()


def test_every_test_passes_item_runs_on_the_hosted_gate() -> None:
    """The hosted dod-verify gate runs hosted items only.

    A test_passes item scoped local_done_gate verifies 0 of 1 checks there
    (NO_CHECKS_VERIFIED) and turns the required check red.
    """
    for item in _contract()["dod_evidence"]:
        if any(c.get("check_type") == "test_passes" for c in item["checks"]):
            assert item.get("execution_scope") != "local_done_gate", item["id"]
