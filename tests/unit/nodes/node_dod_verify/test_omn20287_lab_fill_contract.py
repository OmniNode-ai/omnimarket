# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-20287 -- the lab-fill contract declares only the criteria the ticket carries.

The live OMN-20287 carries AC1 to AC4: delegation completion with its routing
share (AC1), the delegated code edit loop's delegate run ids (AC2), the node
cutovers (AC3) and the endpoint gate (AC4). The contract still declared AC5 to AC10.
The real criteria check refused those absent labels and the missing AC2
declaration. This regression requires: the editable requirements declare AC1 to AC4 only, AC2 is declared and
claimed, and a carrier appended to ``dod_evidence`` retires each deleted
claim through ``supersedes_ac_binding`` without weakening a gate or editing a
historical entry.

The check runs the real ``extract_criteria_pins`` and ``evaluate_criteria`` API
over the contract as committed, against a recorded ticket body carrying AC1 to
AC4 -- no live Linear read.

* The contract matches the recorded ticket with every deleted claim retired.
* Dropping one AC10 retirement restores ``DELETED`` drift naming that item.
* No label outside AC1 to AC4 stays declared.
* No retirement names a criterion the ticket still carries.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.models.model_criteria_drift import ModelCriteriaCheck
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    evaluate_criteria,
    extract_criteria_pins,
)
from tests.unit.nodes.node_dod_verify.omn_20858_ticket_reader import (
    RecordedTicketReader,
    criteria_body,
)

pytestmark = pytest.mark.unit

_TICKET_ID = "OMN-20287"
_CONTRACT_PATH = Path(__file__).resolve().parents[4] / "contracts" / "OMN-20287.yaml"

#: The recorded live ticket body: AC1 to AC4 and nothing else.
_LIVE_CRITERIA = {
    "AC1": "AC1: Every task type lanes use completes through onex delegate on the dev lane without a no-model or budget timeout, routes across .201 and .202 by the routing contract, and stamps caller_lane on every internal run -- falsifier: delegation_events read over 24 h shows a no-model failure, a class whose .202 share is under half its contract weight share, or an internal run with a null caller_lane",
    "AC2": "AC2: An agentic code edit (task text plus a worktree in, verified diff plus receipts and a tool_use rubric verdict out) runs through a contract-driven delegation node, with each model turn an onex delegate run -- falsifier: onex code-edit run on a lab worktree with a declared check makes a model call that has no onex delegate run id in its loop receipt",
    "AC3": "AC3: Each internal caller of a direct model endpoint (delegation_step.py code, lab-run code drafts, harness-delegate GLM path, the rubric adapter, the omniclaude direct callers) is cut over to the node path and its non-canonical path deleted once proven -- falsifier: grep of each listed caller still finds a direct endpoint call after its cutover ticket is Done",
    "AC4": "AC4: A CI gate plus pre-commit hook in each owning repository refuses a new direct model-endpoint call outside the delegation nodes, listing the interim crush path with an expiry tied to its cutover ticket -- falsifier: a planted direct chat-completions call in a test commit passes the gate in any owning repository",
}
_DELETED_LABELS = ("AC5", "AC6", "AC7", "AC8", "AC9", "AC10")
_RETIRED_ITEMS = (
    "dod-omn20287-ac5-deployment-fact-gate",
    "dod-omn20287-ac6-glm-allowance",
    "dod-omn20287-ac7-glm-usage-record",
    "dod-omn20287-ac8-code-edit-turn-run-id",
    "dod-omn20287-ac9-budget-per-task-class",
    "dod-omn20287-lab-fill-routing-order",
    "dod-omn20287-fill-routing-integration-proof",
)
_AC10_INTEGRATION_ITEM = "dod-omn20287-fill-routing-integration-proof"


def _contract() -> dict[str, Any]:
    return yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))


def _criteria_check(contract: dict[str, Any]) -> ModelCriteriaCheck:
    """The real drift check: the contract's pins against the recorded ticket."""
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None, "the contract declares acceptance criteria"
    reader = RecordedTicketReader([criteria_body(_LIVE_CRITERIA)])
    before = reader.read(_TICKET_ID)
    after = reader.read(_TICKET_ID)
    return evaluate_criteria(pins, _TICKET_ID, before, after)


def test_every_deleted_claim_is_retired_and_the_ticket_matches() -> None:
    check = _criteria_check(_contract())
    assert check.drift == (), check.message(_TICKET_ID)
    assert check.retired_labels == _DELETED_LABELS
    assert check.retired_item_ids == _RETIRED_ITEMS
    resolution = resolve_retirements(_contract()["dod_evidence"])
    assert resolution.refused == (), resolution.refused


def test_dropping_one_ac10_retirement_produces_deleted_drift() -> None:
    """Negative control: the AC10 claim is held only by its two retirements."""
    contract = _contract()
    removed = 0
    for item in contract["dod_evidence"]:
        entries = item.get("supersedes_ac_binding", [])
        retained = [
            entry
            for entry in entries
            if not (
                entry.get("item") == _AC10_INTEGRATION_ITEM
                and entry.get("label") == "AC10"
            )
        ]
        removed += len(entries) - len(retained)
        if entries:
            item["supersedes_ac_binding"] = retained
    assert removed == 1, "the integration item's AC10 claim has one retirement"
    check = _criteria_check(contract)
    deleted = [d for d in check.drift if d.kind is EnumCriteriaDriftKind.DELETED]
    assert [d.label for d in deleted] == ["AC10"]
    assert deleted[0].item_ids == (_AC10_INTEGRATION_ITEM,)


def test_no_declared_label_outside_ac1_to_ac4_remains() -> None:
    """The requirements block is editable, so its declaration had to move."""
    contract = _contract()
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    assert set(pins.declared_labels) == {"AC1", "AC2", "AC3", "AC4"}


def test_no_retirement_names_a_criterion_the_ticket_carries() -> None:
    contract = _contract()
    for item in contract["dod_evidence"]:
        for entry in item.get("supersedes_ac_binding") or []:
            assert entry.get("label") not in _LIVE_CRITERIA, (
                f"{item.get('id')} retires live criterion {entry.get('label')}"
            )


def test_routing_behavior_remains_bound_to_live_ac1() -> None:
    evidence = _contract()["dod_evidence"]
    retired = resolve_retirements(evidence).pairs
    assert any(
        "AC1" in item.get("binds_ac", [])
        and (item["id"], "AC1") not in retired
        and any(
            check.get("check_type") == "test_passes"
            and "tests/nodes/node_lab_fill_plan_compute/test_lab_fill_routing_order.py"
            in check.get("check_value", "")
            for check in item.get("checks", [])
        )
        for item in evidence
    ), "retiring AC10 must retain the routing behavior check under current AC1"
