"""OMN-21957's contract declares every criterion the live ticket carries.

The ticket carries AC1 to AC6. A contract that declares only AC2 to AC5 reads as
CRITERIA_DRIFT (ADDED AC1, ADDED AC6) at dod-verify. AC1 (the report) and AC6 (the
runner call site) are not delivered by this change, so they are declared in the
requirements, which states the criterion without claiming it, and no dod_evidence
item binds either one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-21957.yaml"

_LIVE = """## Acceptance criteria

- [ ] AC1: a report counts, from the last four days of TERMINAL rows, the lanes that ended because the target was already merged, closed, superseded or owned, with the slot minutes each cost, each row cited by timestamp and lane -- falsifier: a read of the report's table against the ledger rows it cites
- [ ] AC2: a node in omnimarket with its own contract.yaml refuses a launch when the named PR is not open, is queued or merged, or its head differs from the expected head, when the ticket or plan task is done by a merged PR, or when a live CLAIM owns the target -- falsifier: uv run pytest -k launch_validity -q in omnimarket
- [ ] AC3: a failed or unreadable live read refuses and names the read that failed, never passes -- falsifier: uv run pytest -k launch_validity_read_failure -q
- [ ] AC4: the mode (report-only or refuse) and every limit are read from the contract and its overlay with no literal in the handler, report-only emits one would-refuse record per refusal and never blocks, and a replay over the last four days of recorded launches prints the would-refuse count -- falsifier: uv run pytest -k launch_validity_replay -q against the recorded fixture rows, plus the node's printed count line
- [ ] AC5: the node gives identical decisions on the in-memory overlay and on the Redpanda overlay -- falsifier: uv run pytest -k launch_validity_parity -q with the bus overlay selected
- [ ] AC6: the remote-lane runner calls the node at launch, at the same call site as the andon check, and makes no read beyond the watcher and one onex scm pr-view per named PR -- falsifier: uv run pytest plugins/omni/skills/remote-lane/tests -q -k launch_validity_call, which counts the reads
"""


def _document() -> dict:
    return yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))


def test_contract_has_no_criteria_drift_against_the_live_ticket() -> None:
    document = _document()
    pins = extract_criteria_pins(document, document["dod_evidence"])
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-21957", _LIVE)
    assert [(d.kind.value, d.label) for d in drift] == []


def test_undelivered_criteria_are_declared_but_never_bound() -> None:
    document = _document()
    declared = {
        a["id"] for r in document["requirements"] for a in r["acceptance"]
    }
    assert {"AC1", "AC6"} <= declared
    bound = {
        label
        for item in document["dod_evidence"]
        for label in item.get("binds_ac", [])
    }
    assert not {"AC1", "AC6"} & bound
