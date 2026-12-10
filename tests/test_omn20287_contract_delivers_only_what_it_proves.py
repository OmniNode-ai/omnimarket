# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-20287.yaml binds only the criterion the lab-fill routing change proves.

repo-evidence / dod-verify ran every bound test at the merge base and refused an item whose test
already passes there (the always-pass control). The contract once rebound the code-edit run-id
item to AC2, whose fix merged earlier, and named that merged fix in a commit trailer; the trailer
makes the verifier refuse any product change in the same pull request. The contract now names the
labels this change delivers and leaves the code-edit run-id item bound to the criterion it was
carried with.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-20287.yaml"
ROUTING_ITEM = "dod-omn20287-lab-fill-routing-order"
CARRIED_ITEM = "dod-omn20287-ac8-code-edit-turn-run-id"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _items() -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in _document()["dod_evidence"]}


def test_contract_names_the_one_label_it_delivers() -> None:
    assert _document().get("delivers") == ["AC1"]


def test_routing_item_binds_the_delivered_label() -> None:
    assert _items()[ROUTING_ITEM]["binds_ac"] == ["AC1"]


def test_already_merged_fix_item_is_not_rebound_to_a_new_criterion() -> None:
    assert _items()[CARRIED_ITEM]["binds_ac"] == ["AC8"]


def test_no_requirement_claims_a_criterion_this_change_cannot_prove() -> None:
    labels = {
        criterion["id"]
        for requirement in _document()["requirements"]
        for criterion in requirement.get("acceptance", [])
    }
    assert "AC2" not in labels
