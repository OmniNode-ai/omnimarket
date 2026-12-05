# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant provisioning item of contracts/OMN-25856.yaml names a criterion the ticket no longer carries only with a recorded retirement.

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

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-25856.yaml"
ITEM_ID = "dod-omn25856-tenant-answers-missing-overlay"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _item(document: dict[str, Any]) -> dict[str, Any]:
    (item,) = [e for e in document["dod_evidence"] if e["id"] == ITEM_ID]
    return item


def _declared_acs(document: dict[str, Any]) -> set[str]:
    return {ac["id"] for req in document["requirements"] for ac in req["acceptance"]}


def _retired_labels(document: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (retired["item"], retired["label"])
        for item in document["dod_evidence"]
        for retired in item.get("supersedes_ac_binding", [])
    }


def test_declared_criteria_are_the_live_ticket_criteria_and_unique() -> None:
    document = _document()
    ids = [ac["id"] for req in document["requirements"] for ac in req["acceptance"]]
    assert len(ids) == len(set(ids)), f"a criterion is declared twice: {ids}"
    # The live ticket carries AC1 to AC6; the contract never declares a criterion beyond them.
    assert set(ids) <= {f"AC{n}" for n in range(1, 7)}, ids


def test_item_label_is_retired_because_the_ticket_dropped_it() -> None:
    document = _document()
    bound = set(_item(document).get("binds_ac", []))
    undeclared = bound - _declared_acs(document)
    assert undeclared, (
        "the item binds only declared criteria; this test expects its retired label"
    )
    retired = _retired_labels(document)
    for label in undeclared:
        assert (ITEM_ID, label) in retired, (
            f"{ITEM_ID} binds {label}, which the ticket dropped, with no retirement"
        )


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
