# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856: the contract declares the six criteria its ticket carries and reads no drift.

The ticket was edited to AC1 to AC6. The contract still declared AC13 (twice) and
lacked AC4 and AC5, so the criteria-drift check read AC13 as deleted and AC4 and AC5 as
added, and the handoff was refused. The contract now declares exactly AC1 to AC6.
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

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25856.yaml"
TICKET_LABELS = ("AC1", "AC2", "AC3", "AC4", "AC5", "AC6")
TICKET_BODY = "## Acceptance criteria\n\n" + (
    "- [ ] AC1: onex scm job-log returns a log body for a failed CI job, a probe alarms to an owner after two failed reads, and omnimarket dev, overlays main and omnibase_internal main pass their own required checks with a red-main alarm within one hour -- falsifier: onex scm job-log run on a known failed job id returns an empty body, or a red main stays unalarmed for over one hour in the alarm log\n"
    "- [ ] AC2: the Temporal prove-running workflow runs hourly on h051 from one declared revision and writes one result per NOT RUNNING change, with no Claude placement agents for proof and a fill tick under 1 million Claude tokens -- falsifier: the workflow history on h051 shows a missed hour or two revisions, or a fill tick token count read from its receipt is 1 million or more\n"
    "- [ ] AC3: layer-0 NOT RUNNING is under 25 by 2026-11-19 18:00Z and under 10 by 2026-11-20 18:00Z -- falsifier: the throughput tick NOT RUNNING count read at each of the two times is at or above its bound\n"
    "- [ ] AC4: one ticket moves to Done through the ticket node on dev, then the sprint closer clears merged tickets -- falsifier: onex ticket read on that ticket shows a state other than Done, or the sprint closer run leaves a merged ticket open\n"
    "- [ ] AC5: omnimarket 6335 has a clean review and the h053 alarm check runs from merged code -- falsifier: the review of omnimarket 6335 holds an open finding, or the h053 alarm check run reads a revision that is not the merged one\n"
    "- [ ] AC6: one customer event passes through the cloud gateway door end to end -- falsifier: the bus trace for one customer event id lacks the gateway door hop or the final delivery row\n"
)


def _drift(contract: dict[str, object]) -> list[str]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    pins = extract_criteria_pins(contract, items)
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-25856", TICKET_BODY)
    return [d.summary() for d in drift]


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _drift(contract) == []


def test_requirements_declare_exactly_the_ticket_labels() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    declared = [
        ac["id"] for req in contract["requirements"] for ac in req["acceptance"]
    ]
    assert sorted(declared) == sorted(TICKET_LABELS)


def test_seeded_control_a_stray_label_is_read_as_drift() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    contract["requirements"][0]["acceptance"].append(
        {"id": "AC13", "statement": "AC13: stray -- falsifier: recorded"}
    )
    assert any("AC13" in line for line in _drift(contract))
