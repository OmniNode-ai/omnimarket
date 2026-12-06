# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reducer judge item of contracts/OMN-19609.yaml binds a criterion of its own.

The repo-evidence control refuses a pull request whose bound checks are all carried unchanged from the merge
base, so the item this change adds has to name an acceptance criterion the contract declares.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.occ_replay import (
    carried_evidence_ids,
    must_fail_control_line,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-19609.yaml"
ITEM_ID = "dod-omn19609-reducer-judge-file-guards"
REQUIREMENT_ID = "req-omn19609-reducer-judge-file-guards"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _item(document: dict[str, Any]) -> dict[str, Any]:
    (item,) = [e for e in document["dod_evidence"] if e["id"] == ITEM_ID]
    return item


def _declared_acs(document: dict[str, Any]) -> list[str]:
    return [ac["id"] for req in document["requirements"] for ac in req["acceptance"]]


def test_item_owns_a_criterion_declared_once() -> None:
    document = _document()
    own = [
        ac["id"]
        for req in document["requirements"]
        if req["id"] == REQUIREMENT_ID
        for ac in req["acceptance"]
    ]
    assert own, "the reducer judge requirement declares no criterion"
    for ac_id in own:
        assert _declared_acs(document).count(ac_id) == 1
    assert set(own) == set(_item(document).get("binds_ac", []))


def test_control_accepts_the_item_as_own_evidence() -> None:
    document = _document()
    base = {"dod_evidence": [e for e in document["dod_evidence"] if e["id"] != ITEM_ID]}
    carried = carried_evidence_ids(document, base)
    assert ITEM_ID not in carried
    result = {
        "checks": [
            {
                "evidence_id": ITEM_ID,
                "binds_ac": _item(document).get("binds_ac", []),
                "status": "failed",
            }
        ]
    }
    line = must_fail_control_line(
        result, result, carried_ids=carried, test_only=False, at_merge_base=False
    )
    assert line.startswith("passed"), line
