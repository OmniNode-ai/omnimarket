# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26911: the contract binds the delivered criteria of the live ticket, one test file each.

The host-overlay-env item of the earlier test-only change keeps its checks; the
criterion it bound is no longer on the ticket, so its binding is retired.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.ci.test_repo_evidence_caller_workflow import contract_binds_violations

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "contracts" / "OMN-26911.yaml"


def _contract() -> dict[str, object]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def test_the_omn26911_contract_satisfies_the_binding_rule() -> None:
    assert contract_binds_violations(CONTRACT.name, _contract()) == []


def test_each_delivered_criterion_binds_its_own_test_file() -> None:
    contract = _contract()
    delivered = ["AC1", "AC2", "AC3", "AC4"]
    assert contract["delivers"] == delivered
    declared = [
        acceptance["id"]
        for requirement in contract["requirements"]
        for acceptance in requirement.get("acceptance", [])
    ]
    assert declared == delivered
    items = {item["id"]: item for item in contract["dod_evidence"]}
    files = {
        "AC1": "test_golden.py",
        "AC2": "test_fault_injection.py",
        "AC3": "test_isolation.py",
        "AC4": "test_overlay_refusal.py",
    }
    for label, name in files.items():
        item = items[f"dod-omn26911-shadow-{label.lower()}"]
        assert item["binds_ac"] == [label]
        (check,) = item["checks"]
        assert f"node_ci_red_decision_shadow_effect/{name} " in check["check_value"]


def test_the_criteria_the_ticket_dropped_are_retired() -> None:
    retired = {
        (entry["item"], entry["label"])
        for item in _contract()["dod_evidence"]
        for entry in item.get("supersedes_ac_binding", [])
    }
    assert retired == {
        ("dod-omn26911-hook-calibration-hermetic", "AC6"),
        ("dod-omn26911-host-overlay-env-stripped", "AC7"),
    }
