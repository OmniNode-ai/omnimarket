# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-27762.yaml delivers only the criteria hosted dod-verify can run.

repo-evidence / dod-verify runs every bound item at the head and again at the merge base. An item
scoped local_done_gate runs at neither, so its control cannot run and the job refuses the whole
contract. AC4 (one tick on a lab host, read back over the ledger route) is proven on the lab, not
on a hosted runner, so the contract keeps one unbound integration-proof item for the local Done gate and delivers AC1 to AC3.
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


def test_contract_delivers_the_three_hosted_provable_labels() -> None:
    assert _document().get("delivers") == ["AC1", "AC2", "AC3"]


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


def test_requirements_list_only_the_delivered_criteria() -> None:
    """Every criterion a contract lists must be bound (tests/ci binds test), so AC4 stays off it."""
    document = _document()
    labels = {
        criterion["id"]
        for requirement in document["requirements"]
        for criterion in requirement.get("acceptance", [])
    }
    assert labels == set(document["delivers"])
    assert "AC4" not in labels
