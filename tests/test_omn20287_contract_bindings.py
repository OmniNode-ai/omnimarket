# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-20287.yaml binds only live ticket criteria and retires only labels an item claims.

The hosted receipt gate counts an item whose binding this change edits as the change's own
evidence; an item whose test already passes at the merge base then fails the must-fail
control as always-pass. A retirement naming an (item, label) pair the item does not claim
is refused (RETIREMENT_LABEL_NOT_BOUND).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-20287.yaml"
LIVE_AC1 = (
    "AC1: Every task type lanes use completes through onex delegate on the dev lane "
    "without a no-model or budget timeout, routes across .201 and .202 by the routing "
    "contract, and stamps caller_lane on every internal run -- falsifier: "
    "delegation_events read over 24 h shows a no-model failure, a class whose .202 "
    "share is under half its contract weight share, or an internal run with a null "
    "caller_lane"
)
OWN_ITEM = "dod-omn20287-lab-fill-routing-order"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _items(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in document["dod_evidence"]}


def _declared(document: dict[str, Any]) -> dict[str, str]:
    return {
        criterion["id"]: criterion["statement"]
        for requirement in document["requirements"]
        for criterion in requirement["acceptance"]
    }


def test_declared_criteria_carry_the_live_ticket_text() -> None:
    declared = _declared(_document())
    assert declared == {"AC1": LIVE_AC1}


def test_own_item_binds_the_declared_criterion() -> None:
    document = _document()
    assert set(_items(document)[OWN_ITEM]["binds_ac"]) <= set(_declared(document))


def test_every_retirement_names_a_label_its_item_claims() -> None:
    items = _items(_document())
    for retired in items[OWN_ITEM].get("supersedes_ac_binding", []):
        target = items[retired["item"]]
        assert retired["label"] in target.get("binds_ac", []), retired


def test_every_other_item_claims_only_retired_or_declared_labels() -> None:
    document = _document()
    items = _items(document)
    retired = {
        (r["item"], r["label"])
        for r in items[OWN_ITEM].get("supersedes_ac_binding", [])
    }
    for item_id, item in items.items():
        for label in item.get("binds_ac", []):
            assert label in _declared(document) or (item_id, label) in retired, (
                item_id,
                label,
            )
