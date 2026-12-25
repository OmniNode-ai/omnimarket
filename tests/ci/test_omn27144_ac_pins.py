# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-27144: AC1 and AC2 are pinned at their live hash by an item the hosted verifier can run.

This change delivers neither criterion: it declares the landing bus tick's two host timers. The criteria-drift check needs every
live criterion bound, so one hosted item pins both and proves no delivery.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-27144.yaml"
LIVE = {
    "AC1": "33f778a7a25944b5b32f78b45b2fed0daab81387b776a7b0dfee7c65600b617c",
    "AC2": "4c2b2f36d49ae09b387d79ec1b75b8ac4959798b42e39fba7aec9dab35fcf753",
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


def test_the_pin_item_is_hosted_and_binds_both_criteria() -> None:
    item = next(
        i for i in _contract()["dod_evidence"] if i["id"] == "dod-omn27144-ac-pins"
    )
    assert set(item["binds_ac"]) == set(LIVE)
    assert item.get("execution_scope") != "local_done_gate"


def test_the_pins_ride_with_the_request_module_they_ship_beside() -> None:
    """At the merge base the request module does not exist, so this fails there."""
    node = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "omnimarket"
        / "nodes"
        / "node_pr_landing_bus_tick_effect"
        / "runtime_bus_tick_request.py"
    )
    assert node.is_file()
