# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27062: the declared-settings item binds a criterion of its own.

The hosted must-fail control reads zero bound checks when no dod_evidence item
carries ``binds_ac``, and refuses the contract. The declared-settings test file
does not exist at the merge base, so a bound item running it fails there.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.ci.test_repo_evidence_caller_workflow import contract_binds_violations

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "contracts" / "OMN-27062.yaml"
ITEM_ID = "dod-omn27062-declared-settings-accepted"


def _contract() -> dict[str, object]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def test_the_omn27062_contract_satisfies_the_binding_rule() -> None:
    assert contract_binds_violations(CONTRACT.name, _contract()) == []


def test_the_declared_settings_item_binds_ac5_and_the_contract_declares_it() -> None:
    contract = _contract()
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    item = next(i for i in items if i["id"] == ITEM_ID)
    assert item["binds_ac"] == ["AC5"]
    declared = [
        acceptance["id"]
        for requirement in contract["requirements"]
        for acceptance in requirement.get("acceptance", [])
    ]
    assert "AC5" in declared
    assert contract["delivers"] == ["AC5"]
