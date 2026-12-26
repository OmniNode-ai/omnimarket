# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-18925: contracts/OMN-18925.yaml carries accepted bindings for AC19 and AC20.

An accepted binding is recorded under context.ac_binding_provenance with the
sha256 of the criterion statement (whitespace normalised), so a change to the
criterion's line leaves the record stale.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "OMN-18925.yaml"
ACCEPTED = (
    ("AC19", "dod-omn18925-every-ending-reason"),
    ("AC20", "dod-omn18925-unclear-failures-day-count"),
)


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-18925.yaml must be a mapping"
    return loaded


def _statement(contract: dict[str, Any], label: str) -> str:
    for requirement in contract["requirements"]:
        for acceptance in requirement["acceptance"]:
            if acceptance["id"] == label:
                return str(acceptance["statement"])
    raise AssertionError(f"{label} is not declared")


@pytest.mark.parametrize(("label", "item_id"), ACCEPTED)
def test_binding_is_accepted_by_a_second_lane_at_the_live_text(
    label: str, item_id: str
) -> None:
    contract = _load()
    records = [
        record
        for record in contract["context"]["ac_binding_provenance"][item_id]
        if record["label"] == label
    ]
    assert len(records) == 1
    assert records[0]["criterion_hash"] == criterion_hash(_statement(contract, label))
    assert records[0]["accepted_by"] != records[0]["proposed_by"]
    items = {item["id"]: item for item in contract["dod_evidence"]}
    assert label in items[item_id]["binds_ac"]
