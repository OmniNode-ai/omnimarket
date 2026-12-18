# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-27762.yaml delivers only the criteria hosted dod-verify can run.

repo-evidence / dod-verify runs every bound item at the head and again at the merge base. An item
scoped local_done_gate runs at neither, so its control cannot run and the job refuses the whole
contract. AC4 (one tick on a lab host, read back over the ledger route) is proven on the lab, not
on a hosted runner, so the contract keeps one unbound integration-proof item for the local Done gate.
The model-literal follow-up (this change) proves AC2 only, through its own bound dod_evidence item,
so the delivers list names AC2; the requirements keep AC1 to AC3, each bound to a hosted item.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-27762.yaml"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_contract_delivers_only_the_criterion_this_change_proves() -> None:
    assert _document().get("delivers") == ["AC2"]


def test_the_delivered_criterion_is_bound_by_the_model_literal_item() -> None:
    items = {item["id"]: item for item in _document()["dod_evidence"]}
    assert items["dod-omn27762-ac2-no-model-literal"]["binds_ac"] == ["AC2"]


def test_lab_only_item_is_unbound_so_hosted_control_never_runs_it() -> None:
    items = {item["id"]: item for item in _document()["dod_evidence"]}
    lab_item = items["dod-omn27762-integration-proof"]
    assert lab_item["execution_scope"] == "local_done_gate"
    assert not lab_item.get("binds_ac")


def test_no_hosted_item_binds_the_lab_only_criterion() -> None:
    bound = {
        ac for item in _document()["dod_evidence"] for ac in item.get("binds_ac", [])
    }
    assert "AC4" not in bound


def test_requirements_list_only_hosted_bound_criteria_and_cover_the_delivered_ones() -> (
    None
):
    """Every criterion a contract lists must be bound (tests/ci binds test), so AC4 stays off it."""
    document = _document()
    labels = {
        criterion["id"]
        for requirement in document["requirements"]
        for criterion in requirement.get("acceptance", [])
    }
    bound = {ac for item in document["dod_evidence"] for ac in item.get("binds_ac", [])}
    assert set(document["delivers"]) <= labels
    assert labels == bound
    assert "AC4" not in labels
