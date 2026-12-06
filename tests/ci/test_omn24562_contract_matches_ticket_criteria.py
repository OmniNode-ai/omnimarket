# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24562: the alert channel post policy item pins the live AC1 and every other binding is retired.

The live ticket carries AC1 only. The contract once claimed AC2 to AC16 for work that
shipped under this ticket id and pinned an AC1 text the ticket no longer carries, so the
criteria-drift check read the live AC1 as changed. The contract now pins the live AC1 by
hash in an ac_bindings record of its own item and retires every other claim by entry
(their items still run their own tests). No criterion line is edited.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)
from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24562.yaml"
NEW_ITEM = "dod-omn24562-alert-channel-post-policy"

AC1 = (
    "AC1: a resolved, wired mechanism enforces RULING 2026-11-15T01:57:48Z "
    "lane=orchestrator-31d9, linked to it by a CORRECTION row carrying "
    "mechanism=<repo path> -- falsifier: `python3 "
    "plugins/omni/skills/queue-status/scripts/ruling_mechanisms.py` no longer lists "
    "2026-11-15T01:57:48Z as unmechanized"
)
TICKET_BODY = f"## Acceptance criteria\n\n- [ ] {AC1}\n"


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def _items(contract: dict[str, object]) -> list[dict[str, object]]:
    """The items as the verifier reads them: provenance records rejoin their item."""
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    context = contract.get("context")
    provenance = context.get("ac_binding_provenance", {}) if context else {}
    return [
        {**item, "ac_bindings": provenance[item["id"]]}
        if item["id"] in provenance
        else item
        for item in items
    ]


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    contract = _contract()
    pins = extract_criteria_pins(contract, _items(contract))
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-24562", TICKET_BODY)
    assert [d.summary() for d in drift] == []


def test_the_live_criterion_is_pinned_by_hash_on_the_new_item() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == NEW_ITEM)
    records = {r["label"]: r["criterion_hash"] for r in item["ac_bindings"]}
    assert records == {"AC1": criterion_hash(AC1)}


def test_every_gone_binding_is_retired_by_entry() -> None:
    items = _items(_contract())
    retired = {
        (e["item"], e["label"])
        for i in items
        for e in i.get("supersedes_ac_binding", [])
    }
    unretired = [
        (i["id"], label)
        for i in items
        for label in sorted(set(i.get("binds_ac") or []) - {"AC1"})
        if (i["id"], label) not in retired
    ]
    assert unretired == []
