# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The contract of OMN-24052 reads no criteria drift against the live ticket's seven criteria."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24052.yaml"

LIVE = """## Acceptance criteria

- [ ] AC1: the overlay store reader reads the projection's snapshot from the bus lane its overlay names in snapshot_bus_lane and keeps its readings, fleet record and fleet projection on the broker it names today -- falsifier: uv run pytest tests/unit/nodes/node_overlay_store/test_snapshot_bus_lane.py -q -n 0 --no-cov fails when the reader opens the old broker for the snapshot
- [ ] AC2: an overlay without snapshot_bus_lane reads exactly as before, and a lane name given with no broker backend is refused -- falsifier: uv run pytest tests/unit/nodes/node_overlay_store/test_snapshot_bus_lane.py -q -n 0 --no-cov -k "absent or refused"
- [ ] AC3: the loader's broker row and the reader's snapshot row for the lab logins are declared as additions only, and the loader and snapshot topics match the node contracts -- falsifier: uv run pytest tests/test_broker_acl_overlays.py -q -k overlay_store fails when a topic name or an operation drifts
- [ ] AC4: integrated: after the merge reaches the running runtime and one loader tick, the projection's consumer group on the dev broker has a member and lag 0 -- falsifier: the group shows no member or a lag above 0 after the tick
- [ ] AC5: integrated: after the same tick every overlay in the store on h053 has a loaded_at stamp under one hour old and the lab_hosts snapshot shows h106 available false -- falsifier: any stamp older than one hour, or h106 without available false, on h053 after the tick
- [ ] AC14: a settings store whose oldest waiting request is older than the declared bound raises one post while it lasts, from the lab-wide sender only, a queue that could not be read is said and never posted or called well, and the episode closes when the store answers -- falsifier: uv run pytest tests/nodes/node_silent_failure_alarm_effect/test_settings_wait_alarm_omn24052.py -q -n 0 --no-cov fails when a second tick posts again or an unread queue reads well
- [ ] AC9: every ledger row the silent-failure alarm appends carries a ticket cell and passes the row grammar, so the tick-liveness row is written -- falsifier: uv run pytest tests/nodes/node_silent_failure_alarm_effect/test_friction_row_grammar.py -q, failing at the merge base
"""


def _drift(contract: dict) -> list[tuple[str, str]]:
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-24052", LIVE)
    return [(d.kind.value, d.label) for d in drift]


def test_the_contract_reads_no_drift_against_the_live_criteria() -> None:
    assert _drift(yaml.safe_load(CONTRACT.read_text())) == []


def test_a_deleted_criterion_with_no_retirement_is_found() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    contract["dod_evidence"].append({"id": "planted", "binds_ac": ["AC6"]})
    assert _drift(contract) == [("deleted", "AC6")]


def test_the_live_criteria_are_the_declared_ones() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    declared = [
        a["id"] for r in contract["requirements"] for a in r.get("acceptance", [])
    ]
    assert declared == ["AC1", "AC2", "AC3", "AC4", "AC5", "AC14", "AC9"]
