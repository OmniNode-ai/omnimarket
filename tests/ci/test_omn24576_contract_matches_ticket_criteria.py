# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24576: the contract pins the criteria text its ticket carries, word for word.

The contract once carried an AC1 and an AC4 worded differently from the ticket's own
lines, and bound the AC4 label to a claim the ticket does not make. The criteria-drift
read counts a reworded criterion as one deleted and one added. The contract now pins
the ticket's three public lines as they stand; AC1, AC2 and AC3 keep their own items and AC4
(the install on the lab host, whose line names a private host) is neither declared nor bound.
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

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24576.yaml"

TICKET_CRITERIA = (
    "- [ ] AC1: the grant audit node runs the existing audit on the lab host's issuer"
    " container and returns a typed result with exit 0 for a clean audit, 1 for drift"
    " and 2 for an unreadable container or audit error -- falsifier: env -u PYTHONPATH"
    " uv run --frozen pytest tests/nodes/node_principal_grant_audit_effect -q --no-cov"
    " -n 0 -p no:randomly fails at the merge base because the node does not exist\n"
    "- [ ] AC2: every path, name, role and timeout comes from the node overlay and a"
    " document with a stray, blank or mistyped key is refused -- falsifier: env -u"
    " PYTHONPATH uv run --frozen pytest"
    " tests/nodes/node_principal_grant_audit_effect/test_overlay.py"
    " tests/unit/models/test_node_overlay_documents_omn22478.py -q --no-cov -n 0 -p"
    " no:randomly\n"
    "- [ ] AC3: the registry installer declares the unit principal-grant-audit-systemd"
    " with label onex-principal-grant-audit and a 900 second interval -- falsifier:"
    " env -u PYTHONPATH uv run --frozen pytest"
    " tests/nodes/node_host_installer_registry_units/test_principal_grant_audit_unit.py"
    " -q --no-cov -n 0 -p no:randomly\n"
)
TICKET_BODY = "## Acceptance criteria\n\n" + TICKET_CRITERIA


def _drift(contract: dict[str, object]) -> list[str]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    pins = extract_criteria_pins(contract, items)
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-24576", TICKET_BODY)
    return [d.summary() for d in drift]


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert _drift(contract) == []


def test_ac4_is_not_bound_by_an_item_that_does_not_prove_it() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    bound = {
        label
        for item in contract["dod_evidence"]
        for label in item.get("binds_ac") or []
    }
    assert "AC4" not in bound
    assert contract["delivers"] == ["AC2"]


def test_seeded_control_a_stray_label_is_read_as_drift() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    contract["dod_evidence"][0]["binds_ac"] = ["AC1", "AC9"]
    assert any("AC9" in line for line in _drift(contract))


def test_requirements_pin_the_ticket_lines_word_for_word() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    pinned = {
        ac["id"]: ac["statement"]
        for req in contract["requirements"]
        for ac in req["acceptance"]
    }
    ticket = {
        line[len("- [ ] ") :].split(":", 1)[0]: line[len("- [ ] ") :]
        for line in TICKET_CRITERIA.splitlines()
    }
    assert pinned == ticket
