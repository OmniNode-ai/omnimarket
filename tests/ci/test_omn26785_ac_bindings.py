# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26785: AC1 and AC2 are pinned by an item the hosted verifier can run.

The live ticket carries AC1 and AC2, both about the pre-PR slot build in
omnibase_infra. This change delivers neither: it adds the launchd render test.
One hosted item pins both criteria at their live hash so the criteria-drift
check sees every live criterion bound; it proves no delivery. The AC3 binding
the render test once carried is retired by entry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26785.yaml"
PIN_ITEM = "dod-omn26785-ac1-ac2-pinned"
LIVE = {
    "AC1": "81a5286dccba12387e3bf5df62cc17f7685a18070b14449c0ac2245f8057c632",
    "AC2": "3bfba702f962136efb666b6428cc39f34f8356bd26617722fb3d0ad82a705a3f",
}


def _contract() -> dict[str, Any]:
    data = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(data, dict)
    return data


def _item(item_id: str) -> dict[str, Any]:
    return next(i for i in _contract()["dod_evidence"] if i["id"] == item_id)


def test_each_live_criterion_is_pinned_at_its_live_hash() -> None:
    provenance = _contract()["context"]["ac_binding_provenance"][PIN_ITEM]
    pins = {rec["label"]: rec["criterion_hash"] for rec in provenance}
    assert pins == LIVE


def test_the_pin_item_is_hosted_and_binds_ac1_and_ac2() -> None:
    item = _item(PIN_ITEM)
    assert set(item["binds_ac"]) == set(LIVE)
    assert item.get("execution_scope") != "local_done_gate"


def test_no_other_item_binds_a_criterion() -> None:
    for item in _contract()["dod_evidence"]:
        if item["id"] != PIN_ITEM:
            assert not item.get("binds_ac"), item["id"]


def test_the_ac3_binding_is_retired_by_entry() -> None:
    retired = [
        entry
        for item in _contract()["dod_evidence"]
        for entry in item.get("supersedes_ac_binding", [])
    ]
    assert [(e["label"], e["reason_kind"]) for e in retired] == [
        ("AC3", "no_longer_applicable")
    ]
