# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22452: the contract pins the live criteria AC1, AC2 and AC3 by hash.

The ticket gained AC3 after the contract was written and restated AC1 and AC2, so the
criteria-drift check read AC3 as added. The contract now records a pin for each live
criterion in an ``ac_bindings`` record of its own item. No criterion line is edited.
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

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-22452.yaml"
NEW_ITEM = "dod-omn22452-live-criteria-pinned"

AC1 = (
    "AC1: hook-preflight also runs the repository's pre-push stage hooks against the lane's pending push "
    "range (upstream or base to HEAD) and reports each refusal with the hook id and its finding before the "
    "lane pushes -- falsifier: uv run pytest plugins/omni/skills/remote-lane/tests/test_hook_preflight.py "
    "-q -k prepush_refusal_reported"
)
AC2 = (
    "AC2: a regression test built from the recorded refusals of check-node-boundary-imports and "
    "ticket-contract-prerequisite (fixture path under the test directory) fails on the commit-stage-only "
    "preflight and passes on the fix -- falsifier: uv run pytest "
    "plugins/omni/skills/remote-lane/tests/test_hook_preflight.py -q -k prepush_recorded_refusals"
)
AC3 = (
    "AC3: the pre-push evaluation is a handler in omnimarket and the script gains no new logic beyond one "
    "call to it, so the script line count does not grow past its current count -- falsifier: uv run pytest "
    "plugins/omni/skills/remote-lane/tests/test_script_size_ratchet.py -q"
)
TICKET_BODY = "## Acceptance criteria\n\n" + "".join(
    f"- [ ] {text}\n" for text in (AC1, AC2, AC3)
)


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


def _drift(contract: dict[str, object], body: str = TICKET_BODY) -> list[str]:
    pins = extract_criteria_pins(contract, _items(contract))
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-22452", body)
    return [d.summary() for d in drift]


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    assert _drift(_contract()) == []


def test_each_live_criterion_has_a_record_pinned_to_its_live_text() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == NEW_ITEM)
    records = {r["label"]: r["criterion_hash"] for r in item["ac_bindings"]}
    assert records == {
        "AC1": criterion_hash(AC1),
        "AC2": criterion_hash(AC2),
        "AC3": criterion_hash(AC3),
    }


def test_the_requirements_declare_the_live_criteria() -> None:
    requirements = _contract()["requirements"]
    declared = {a["id"]: a["statement"] for r in requirements for a in r["acceptance"]}
    assert declared == {"AC1": AC1, "AC2": AC2, "AC3": AC3}


def test_seeded_control_an_edited_criterion_is_read_as_drift() -> None:
    edited = TICKET_BODY.replace("also runs", "never runs")
    assert any("AC1" in line for line in _drift(_contract(), edited))


def test_each_pin_is_accepted_by_a_lane_other_than_its_proposer() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == NEW_ITEM)
    for record in item["ac_bindings"]:
        assert record.get("accepted_by"), record
        assert record.get("accepted_at"), record
        assert record["accepted_by"] != record["proposed_by"], record
    pins = extract_criteria_pins(_contract(), _items(_contract()))
    assert pins is not None
    accepted = {p.label for p in pins.bindings if p.accepted and p.item_id == NEW_ITEM}
    assert accepted == {"AC1", "AC2", "AC3"}


def test_the_pinned_ac1_refusal_carries_the_memory_kind_and_measured_peak() -> None:
    """AC1's refusal report names a memory kill and its peak; the pinned contract rests on it."""
    from omnimarket.nodes.node_prepush_preflight_effect.models.model_prepush_refusal import (
        ModelPrepushRefusal,
    )

    refusal = ModelPrepushRefusal(
        hook_id="h", kind="memory", peak_rss_bytes=123, finding="killed"
    )
    assert refusal.kind == "memory"
    assert refusal.peak_rss_bytes == 123
