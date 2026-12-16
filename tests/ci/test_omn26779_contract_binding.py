# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26779: contracts/OMN-26779.yaml binds both criteria to hosted-runnable items.

The three host inspection reports live under the registry's .claude_scratch/reports,
which hosted CI does not hold, so the items that read them run in the local Done
gate and carry no binds_ac (the hosted verifier refuses a local_done_gate item that
binds a criterion). Each criterion is bound to a hosted test_passes item that reads
the contract the way the verifier does.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "OMN-26779.yaml"
CRITERIA = ("AC1", "AC2")


def _items(contract: dict[str, Any]) -> list[dict[str, Any]]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    return items


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-26779.yaml must be a mapping"
    return loaded


def _unrefused_binding_labels(contract: dict[str, Any]) -> set[str]:
    return {
        label
        for item in _items(contract)
        if not (
            item.get("execution_scope") == "local_done_gate" and item.get("binds_ac")
        )
        for label in item.get("binds_ac", [])
    }


def test_contract_declares_both_criteria() -> None:
    contract = _load()
    declared = {
        acceptance["id"]
        for requirement in contract["requirements"]
        for acceptance in requirement["acceptance"]
    }
    assert declared == set(CRITERIA)


def test_every_criterion_is_bound_by_an_item_the_hosted_verifier_accepts() -> None:
    assert _unrefused_binding_labels(_load()) == set(CRITERIA)


def test_no_local_done_gate_item_binds_a_criterion() -> None:
    offenders = [
        item["id"]
        for item in _items(_load())
        if item.get("execution_scope") == "local_done_gate" and item.get("binds_ac")
    ]
    assert offenders == []


def test_a_local_done_gate_binding_is_detected() -> None:
    contract = _load()
    local = next(
        i for i in _items(contract) if i.get("execution_scope") == "local_done_gate"
    )
    local["binds_ac"] = ["AC1"]
    offenders = [
        item["id"]
        for item in _items(contract)
        if item.get("execution_scope") == "local_done_gate" and item.get("binds_ac")
    ]
    assert offenders == [local["id"]]


def test_local_items_read_reports_under_claude_scratch_reports() -> None:
    local = [
        i for i in _items(_load()) if i.get("execution_scope") == "local_done_gate"
    ]
    assert len(local) == 2
    for item in local:
        for check in item["checks"]:
            assert ".claude_scratch/reports/" in check["check_value"]


def test_test_passes_checks_use_the_plain_pytest_shape() -> None:
    for item in _items(_load()):
        for check in item["checks"]:
            if check["check_type"] != "test_passes":
                continue
            parts = shlex.split(check["check_value"])
            assert parts[:3] == ["uv", "run", "pytest"], check["check_value"]
            assert parts[3].startswith("tests/")
            assert (REPO_ROOT / parts[3].split("::")[0]).is_file()
