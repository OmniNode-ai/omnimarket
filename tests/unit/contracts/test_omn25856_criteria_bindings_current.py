# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856: the closer contracts retire obsolete acceptance bindings.

The hourly closer reported criteria drift on OMN-26121, OMN-26678 and OMN-25912:
a contract bound criteria the live ticket no longer carries. Each fixture is the
ticket's acceptance-criteria block as it stood when the bindings were re-read;
the check is dod_verify's own ``compare_criteria`` over the committed contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_FIXTURES = Path(__file__).parent / "fixtures_omn25856"

# OMN-25912 AC1 to AC5 are bound by the omnibase_infra contract; the closer unions
# the contracts of every repository, so those labels are not drift here.
_OWNED_ELSEWHERE = {"OMN-25912": {"AC1", "AC2", "AC3", "AC4", "AC5"}}
_PUBLISHER_RETIREMENTS = {
    ("dod-omn25912-publisher-one-client", "AC6"),
    ("dod-omn25912-publisher-shared-across-threads", "AC6"),
}


def _drift(ticket: str) -> list[str]:
    contract = yaml.safe_load((_ROOT / "contracts" / f"{ticket}.yaml").read_text())
    body = (_FIXTURES / f"criteria_{ticket}.txt").read_text()
    items = contract["dod_evidence"]
    pins = extract_criteria_pins(contract, items)
    if pins is None:
        # The publisher contract has no local criteria after both claims retire.
        assert ticket == "OMN-25912", f"{ticket} carries no criteria"
        retirements = resolve_retirements(items)
        assert not retirements.refused
        assert retirements.pairs.issuperset(_PUBLISHER_RETIREMENTS)
        return []
    found = compare_criteria(pins, ticket, body)[0]
    return [
        f"{d.kind.value}:{d.label}"
        for d in found
        if not (
            d.kind.value == "added" and d.label in _OWNED_ELSEWHERE.get(ticket, set())
        )
    ]


@pytest.mark.parametrize("ticket", ["OMN-26121", "OMN-26678", "OMN-25912"])
def test_contract_reads_current_against_ticket_criteria(ticket: str) -> None:
    assert _drift(ticket) == []


def test_control_a_dropped_label_is_reported() -> None:
    contract = yaml.safe_load((_ROOT / "contracts" / "OMN-26678.yaml").read_text())
    body = (_FIXTURES / "criteria_OMN-26678.txt").read_text()
    body = "\n".join(
        line for line in body.splitlines() if not line.startswith("- [ ] AC3")
    )
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    found = compare_criteria(pins, "OMN-26678", body)[0]
    assert [f"{d.kind.value}:{d.label}" for d in found] == ["deleted:AC3"]


def test_goal_contract_retires_deleted_criteria() -> None:
    drift = _drift("OMN-25856")
    assert [finding for finding in drift if finding.startswith("deleted:")] == []


def test_goal_contract_retires_legacy_evidence_of_reused_labels() -> None:
    contract = yaml.safe_load((_ROOT / "contracts/OMN-25856.yaml").read_text())
    retirements = resolve_retirements(contract["dod_evidence"])
    assert not retirements.refused
    assert {
        ("dod-omn25856-ac1-no-orphan-after-timeout", "AC1"),
        ("dod-omn25856-inkling-priced-local", "AC2"),
        ("dod-omn25856-ac2-start-command-budget", "AC3"),
        ("dod-omn25856-gateway-named-tests-not-run-outcome", "AC6"),
        ("dod-omn25856-named-tests-exit-4-5-not-run", "AC6"),
    } <= retirements.pairs
