# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing criteria hold, pure: drift entries, the undelivered and inherited verdicts (OMN-27677).

The rows are the landing controller's own criteria rows (kinds ``criteria_drift_inherited`` and
``criteria_drift_undelivered``, ticks 16464 to 16763), built from the controller code because its decision
log is not readable on the host that ran this test: one row per kind and outcome.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
import yaml

from omnimarket.models.pr_landing_criteria_hold.model_criteria_hold import (
    ModelCriteriaHoldInput,
    ModelCriteriaHoldResult,
)
from omnimarket.nodes.node_pr_landing_criteria_hold_compute.handlers.handler_pr_landing_criteria_hold import (
    HandlerPrLandingCriteriaHold,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
HEAD = "a" * 40
TIP = "b" * 40
BASE = "c" * 40
BLOCKED = "OMN-19998: CRITERIA_DRIFT: AC49 deleted from the ticket"


def _check_result(
    label: str, kind: str, *, pinned: bool, ticket: str = "OMN-19998"
) -> dict[str, object]:
    return {
        "verdict": "drift",
        "merge_blocked": True,
        "head_sha": HEAD,
        "tickets": [
            {
                "ticket_id": ticket,
                "verdict": "drift",
                "contract_path": f"contracts/{ticket}.yaml",
                "drift": [
                    {
                        "kind": kind,
                        "label": label,
                        "item_ids": ["dod-1"],
                        "pinned_hash": "h" if pinned else "",
                    }
                ],
            }
        ],
    }


def _request(**over: object) -> ModelCriteriaHoldInput:
    fields: dict[str, object] = {
        "short": "omnimarket#1",
        "head_sha": HEAD,
        "base_key": "OmniNode-ai/omnimarket:dev",
        "subject": "omnimarket#1",
        "blocked": BLOCKED,
        "check_result": _check_result("AC49", "deleted", pinned=True),
        "merge_base": BASE,
        "head_contracts": {"OMN-19998": {"dod_evidence": [{"id": "dod-1"}]}},
        "base_contracts": {"OMN-19998": {"dod_evidence": [{"id": "dod-1"}]}},
    }
    fields.update(over)
    return ModelCriteriaHoldInput.model_validate(fields)


def _handle(request: ModelCriteriaHoldInput) -> ModelCriteriaHoldResult:
    return HandlerPrLandingCriteriaHold().handle(request)


def test_inherited_drift_is_lifted_with_one_inherited_row() -> None:
    """criteria_drift_inherited:inherited (ticks 16505, 16513): the head keeps the base's contract."""
    result = _handle(_request())
    assert result.hold == ""
    assert [(r.kind, r.outcome) for r in result.rows] == [
        ("criteria_drift_inherited", "inherited")
    ]
    row = result.rows[0]
    assert row.merge_base == BASE
    assert row.head_sha == HEAD
    assert row.criteria_drift[0].label == "AC49"
    assert "inherited from the merge base" in row.detail


def test_every_recorded_criteria_row_of_the_controller_ticks_is_produced() -> None:
    """The recorded ticks (16464 to 16763) performed these criteria kind:outcome rows; the node makes each one."""
    recorded = json.loads(
        (REPO / "tests/fixtures/landing_act_inventory/recorded_ticks.json").read_text()
    )
    expected = {k for k in recorded["performed"] if k.startswith("criteria_drift")}
    undelivered = _request(
        check_result=_check_result("AC9", "added", pinned=False),
        head_contracts={"OMN-19998": {"delivers": ["AC1"]}},
        merge_base=None,
    )
    produced = {
        f"{row.kind}:{row.outcome}"
        for request in (_request(), undelivered)
        for row in _handle(request).rows
    }
    assert expected
    assert produced == expected


def test_inherited_drift_stands_when_the_head_changes_the_contract() -> None:
    result = _handle(
        _request(
            head_contracts={"OMN-19998": {"dod_evidence": [{"id": "dod-1", "x": 1}]}}
        )
    )
    assert result.hold == BLOCKED
    assert result.rows == ()


def test_undelivered_drift_is_lifted_with_one_undelivered_row() -> None:
    """criteria_drift_undelivered:undelivered (ticks 16612, 16624): AC9 is not in the delivers list."""
    result = _handle(
        _request(
            check_result=_check_result("AC9", "added", pinned=False),
            head_contracts={"OMN-19998": {"delivers": ["AC1"]}},
            merge_base=None,
        )
    )
    assert result.hold == ""
    assert [(r.kind, r.outcome) for r in result.rows] == [
        ("criteria_drift_undelivered", "undelivered")
    ]
    assert "does not deliver" in result.rows[0].detail


def test_drift_the_change_delivers_is_held() -> None:
    result = _handle(
        _request(
            check_result=_check_result("AC1", "added", pinned=False),
            head_contracts={"OMN-19998": {"delivers": ["AC1"]}},
            merge_base=None,
        )
    )
    assert result.hold == BLOCKED
    assert result.rows == ()


@pytest.mark.parametrize(
    "blocked", ["", "CRITERIA_UNREADABLE: x", "criteria check not run: y", "other"]
)
def test_holds_that_are_not_drift_pass_through(blocked: str) -> None:
    assert _handle(_request(blocked=blocked)).hold == blocked


def test_node_is_registered_and_its_contract_names_a_command_topic() -> None:
    node = "node_pr_landing_criteria_hold_compute"
    contract = yaml.safe_load(
        (REPO / "src/omnimarket/nodes" / node / "contract.yaml").read_text()
    )
    topic = contract["runtime_dispatch"]["command_topic"]
    assert topic == "onex.cmd.omnimarket.pr-landing-criteria-hold-requested.v1"
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert node in pyproject["project"]["entry-points"]["onex.nodes"]


def test_inventory_row_of_criteria_drift_is_ported_with_this_node() -> None:
    inventory = yaml.safe_load(
        (REPO / "docs/reference/landing_controller_act_inventory.yaml").read_text()
    )
    row = next(r for r in inventory["rows"] if r["kind"] == "criteria_drift")
    assert row["status"] == "ported"
    assert row["nodes"] == ["node_pr_landing_criteria_hold_compute"]
    assert (REPO / "src/omnimarket/nodes" / row["nodes"][0]).is_dir()
