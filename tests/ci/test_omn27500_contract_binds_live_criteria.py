# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27500: the contract binds the criterion its ticket carries that this change delivers.

The ticket carries AC1 and AC2. The contract merged earlier bound an AC3 that the ticket never
carried. It now declares AC2 (one run of the central test harness service reads WORKING after the
reinstall), delivers only AC2, and binds it by a hosted item whose test reads the receipt model. The harness read runs on the lab
host, so only the local Done gate runs it and it binds no criterion.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-27500.yaml"
READ_ITEM = "dod-omn27500-ac2-harness-reads-working"
BOUND_ITEM = "dod-omn27500-ac2-contract-binding"
HARNESS_READ = "node_lab_test_harness_effect read"
TICKET_BODY = (
    "## Acceptance criteria\n\n"
    "- [ ] AC1: the harness unit's installed omnimarket revision equals the omnimarket main revision "
    "at install time -- falsifier: the installed revision compared with the clone's main\n"
    "- [ ] AC2: after the reinstall, one run of the onex-central-test-harness service on the lab host "
    "reads WORKING with a publish time inside the schedule interval -- falsifier: the service start, "
    "then the harness read exits 0\n"
)


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def _drift(contract: dict[str, Any]) -> list[str]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    pins = extract_criteria_pins(contract, items)
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-27500", TICKET_BODY)
    return [d.summary() for d in drift]


def _item(contract: dict[str, Any], item_id: str) -> dict[str, Any]:
    items = contract["dod_evidence"]
    found = [i for i in items if i["id"] == item_id]
    assert len(found) == 1
    item: dict[str, Any] = found[0]
    return item


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    assert _drift(_contract()) == []


def test_contract_delivers_the_live_ac2_only() -> None:
    contract = _contract()
    declared = [
        ac["id"] for req in contract["requirements"] for ac in req["acceptance"]
    ]
    assert declared == ["AC2"]
    assert contract["delivers"] == ["AC2"]


def test_the_harness_read_item_runs_at_the_local_gate_and_binds_nothing() -> None:
    item = _item(_contract(), READ_ITEM)
    assert not item.get("binds_ac")
    assert item["execution_scope"] == "local_done_gate"
    assert [HARNESS_READ in check["check_value"] for check in item["checks"]] == [True]


def test_ac2_is_bound_by_a_hosted_item_that_reads_the_receipt_model() -> None:
    item = _item(_contract(), BOUND_ITEM)
    assert item["binds_ac"] == ["AC2"]
    assert "execution_scope" not in item
    assert [
        "test_omn27500_receipt_model_parses_current_fields.py" in check["check_value"]
        for check in item["checks"]
    ] == [True]


def test_no_item_binds_a_criterion_the_ticket_does_not_carry() -> None:
    contract = _contract()
    bound = {
        label
        for item in contract["dod_evidence"]
        for label in item.get("binds_ac") or []
    }
    assert bound == {"AC2"}


def test_seeded_control_a_stray_label_is_read_as_drift() -> None:
    contract = _contract()
    _item(contract, BOUND_ITEM)["binds_ac"] = ["AC2", "AC3"]
    assert any("AC3" in line for line in _drift(contract))
