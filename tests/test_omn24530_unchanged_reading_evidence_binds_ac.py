# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The no-detail reading item of contracts/OMN-24530.yaml binds AC1 and is its own evidence.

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
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-24530.yaml"
ITEM_ID = "dod-omn24530-ac1-no-detail-reads-as-before"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _item(document: dict[str, Any]) -> dict[str, Any]:
    (item,) = [e for e in document["dod_evidence"] if e["id"] == ITEM_ID]
    return item


def test_item_binds_a_declared_criterion() -> None:
    document = _document()
    declared = {
        ac["id"] for req in document["requirements"] for ac in req["acceptance"]
    }
    bound = _item(document).get("binds_ac")
    assert bound == ["AC1"]
    assert set(bound) <= declared


def test_item_is_new_against_the_base_contract() -> None:
    document = _document()
    base = {"dod_evidence": [e for e in document["dod_evidence"] if e["id"] != ITEM_ID]}
    assert ITEM_ID not in carried_evidence_ids(document, base)


def test_item_check_runs_the_no_detail_golden() -> None:
    (check,) = _item(_document())["checks"]
    assert check["check_type"] == "test_passes"
    assert "test_join_j2_receipt_detail_omn24036.py" in check["check_value"]
    assert "-k golden" in check["check_value"]
    assert "--frozen" not in check["check_value"]
