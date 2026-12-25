# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The AC1 item of contracts/OMN-24283.yaml runs the criterion's own falsifier and is evidence of its own.

The repo-evidence control refuses a pull request whose bound checks are all carried unchanged from the merge
base, so the item this change adds has to name an acceptance criterion the contract declares. It runs the
whole reader bus test file, the command AC1's falsifier names, where the older AC1 item selects a subset.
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

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-24283.yaml"
ITEM_ID = "dod-omn24283-ac1-whole-file"
FALSIFIER = (
    "uv run pytest tests/unit/handlers/test_delegation_routing_order_reader_bus.py "
    "-q -n 0 --no-cov -p no:cacheprovider"
)


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _item(document: dict[str, Any]) -> dict[str, Any]:
    (item,) = [e for e in document["dod_evidence"] if e["id"] == ITEM_ID]
    return item


def _declared_acs(document: dict[str, Any]) -> set[str]:
    return {ac["id"] for req in document["requirements"] for ac in req["acceptance"]}


def test_item_binds_ac1_and_only_a_declared_criterion() -> None:
    document = _document()
    bound = _item(document).get("binds_ac")
    assert bound == ["AC1"]
    assert set(bound) <= _declared_acs(document)


def test_item_runs_the_whole_reader_bus_file_with_no_selector() -> None:
    (check,) = _item(_document())["checks"]
    assert check["check_type"] == "test_passes"
    assert check["check_value"] == FALSIFIER
    assert "-k" not in check["check_value"].split()
    assert check.get("cwd") == "."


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


def test_control_refuses_when_the_item_is_carried_unchanged() -> None:
    document = _document()
    carried = carried_evidence_ids(document, document)
    assert ITEM_ID in carried
    result = {
        "checks": [
            {
                "evidence_id": ITEM_ID,
                "binds_ac": ["AC1"],
                "status": "failed",
            }
        ]
    }
    line = must_fail_control_line(
        result, result, carried_ids={ITEM_ID}, test_only=False, at_merge_base=False
    )
    assert line.startswith("refused: every bound check is carried unchanged"), line
