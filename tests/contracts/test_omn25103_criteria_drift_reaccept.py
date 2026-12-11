"""The OMN-25103 contract pins the live text of AC2, AC3 and AC5 that other changes prove.

The live ticket carries AC1 to AC6. This slice proves AC1, AC4 and AC6; the omnidash change
proves AC2 and AC3 and the omnibase_infra change proves AC5. Without a pin for each,
criteria-drift names them ADDED and the handoff is refused; a pin at a stale hash is named
EDITED. The pins were proposed by one lane and accepted by a second.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.models.floor_projection.model_floor_projection import (
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25103.yaml"
_LIVE_CRITERIA = (
    "## Acceptance criteria\n"
    "- [ ] AC1: a projection writer, node_projection_floor_integration, consumes `onex.evt.omnimarket.floor-integration-pass.v1` (which node_integration_reading_publish_effect publishes alongside the unchanged snapshot, because the runtime cannot dispatch a snapshot topic to a writer) and serves the newest pass's rows and counts as `onex.snapshot.projection.floor-integration-rows.v1` -- falsifier: uv run pytest tests/nodes/node_projection_floor_integration -q in omnimarket, which fails on dev 13a7e304 because the node does not exist\n"
    "- [ ] AC2: the dashboard's Running figure equals the count of rows the served projection marks running, taken from the served rows with no list or count of its own -- falsifier: npx vitest run -t running_figure_from_served_projection (new) in omnidash, seeding a served projection with a known running count, fails on the commit before the fix\n"
    "- [ ] AC3: when the read fails or returns no projection, the Running figure reads Not measured with the reason, never 0 -- falsifier: npx vitest run -t running_figure_unavailable (new) in omnidash\n"
    "- [ ] AC4: one integration pass publishes both the snapshot and the event, with the same payload -- falsifier: uv run pytest tests/nodes/node_integration_reading_publish_effect/test_integration_pass_event_omn25103.py -q in omnimarket, two of whose three tests fail on dev 13a7e304\n"
    "- [ ] AC5: omnibase_infra vendors the two floor_integration_rows migrations and grants omninode_runtime the table in every topology profile -- falsifier: uv run pytest tests/unit/topology/test_omn25103_floor_integration_vendor.py -q in omnibase_infra, which fails 14 of 14 on dev 75969ce9\n"
    "- [ ] AC6: the integration-proof item's command, and the command it sends to the lab after --, each start with a program a lab host runs, so the lab does not refuse it -- falsifier: uv run pytest -q tests/contracts/test_omn25103_lab_item_allowed_program.py fails on omnimarket dev, where the item starts with env\n"
)
_OTHER_SLICES = ["AC2", "AC3", "AC5"]


def _document() -> dict[str, Any]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _drift(items: list[dict[str, Any]], criteria: str = _LIVE_CRITERIA) -> list[str]:
    pins = extract_criteria_pins(_document(), items)
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-25103", criteria)
    return sorted(f"{d.kind.value}:{d.label}" for d in drift)


def _items() -> list[dict[str, Any]]:
    """The items as the verifier reads them: provenance records rejoin their item.

    The repo bans an ``ac_bindings`` key on a contract item, so the records live
    under ``context.ac_binding_provenance``.
    """
    document = _document()
    provenance = (document.get("context") or {}).get("ac_binding_provenance", {})
    return [
        {**item, "ac_bindings": provenance[item["id"]]}
        if item["id"] in provenance
        else item
        for item in document["dod_evidence"]
    ]


def test_the_live_criteria_show_no_drift() -> None:
    assert _drift(_items()) == []


def test_without_the_pins_the_other_slices_are_added() -> None:
    bare = [{k: v for k, v in i.items() if k != "ac_bindings"} for i in _items()]
    bare = [
        {**i, "binds_ac": []} if i.get("binds_ac") == _OTHER_SLICES else i for i in bare
    ]
    assert _drift(bare) == [
        f"{EnumCriteriaDriftKind.ADDED.value}:{x}" for x in _OTHER_SLICES
    ]


def test_a_reworded_criterion_is_named_edited() -> None:
    reworded = _LIVE_CRITERIA.replace("reads Not measured", "reads zero")
    assert _drift(_items(), reworded) == [f"{EnumCriteriaDriftKind.EDITED.value}:AC3"]


def test_the_pins_are_accepted_by_a_second_lane() -> None:
    records = [r for i in _items() for r in i.get("ac_bindings", [])]
    assert sorted(r["label"] for r in records) == _OTHER_SLICES
    for record in records:
        assert record["proposed_by"]
        assert record["accepted_by"]
        assert record["accepted_by"] != record["proposed_by"]
        assert record["accepted_at"]


def test_the_slice_the_pins_sit_beside_routes_the_pass_event_by_lane() -> None:
    """The pins ride with the AC4 change, so this file fails where that change is absent."""
    overlay = ModelFloorProjectionPublishOverlay(
        bus="kafka",
        bus_lane="dev",
        kafka_bootstrap="floor.example:9092",
        projection_id="integration",
    )
    assert overlay.for_event().kafka_bootstrap is None
    assert overlay.for_event().bus_lane == "dev"
