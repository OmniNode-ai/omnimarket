# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26911: the host-overlay-env item binds a criterion of its own.

The change is test-only, so the hosted must-fail control accepts it only when
every own bound check carries a non-empty ``binds_ac`` and passes at the head.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.ci.test_repo_evidence_caller_workflow import contract_binds_violations

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "contracts" / "OMN-26911.yaml"
ITEM_ID = "dod-omn26911-host-overlay-env-stripped"


def _contract() -> dict[str, object]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def test_the_omn26911_contract_satisfies_the_binding_rule() -> None:
    assert contract_binds_violations(CONTRACT.name, _contract()) == []


def test_the_host_overlay_env_item_binds_ac7_and_the_contract_declares_it() -> None:
    contract = _contract()
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    item = next(i for i in items if i["id"] == ITEM_ID)
    assert item["binds_ac"] == ["AC7"]
    declared = [
        acceptance["id"]
        for requirement in contract["requirements"]
        for acceptance in requirement.get("acceptance", [])
    ]
    assert "AC7" in declared
    assert "AC6" not in declared
