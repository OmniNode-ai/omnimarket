# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The new pin item of contracts/OMN-19609.yaml binds a criterion of its own.

The repo-evidence control refuses a pull request whose bound checks are all carried unchanged from the merge
base, so the items this change adds name the live criteria they pin.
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
ITEM_ID = "dod-omn19609-ac2-pinned"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _item(document: dict[str, Any]) -> dict[str, Any]:
    (item,) = [e for e in document["dod_evidence"] if e["id"] == ITEM_ID]
    return item


def test_item_binds_a_live_criterion_of_its_own() -> None:
    item = _item(_document())
    assert item.get("binds_ac"), "the pin item binds no criterion"
    assert item["binds_ac"] == ["AC2"]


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
