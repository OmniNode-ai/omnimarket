# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26887: contracts/OMN-26887.yaml declares AC1, AC2 and AC3 and pins each by hash.

The contract first carried two criteria numbered AC1 and AC2; the live ticket labels three. Each label needs its
own acceptance record under context.ac_binding_provenance, so these tests read the contract the way the
acceptance gate does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26887.yaml"
ACCEPTED_ITEM = "dod-omn26887-ac1-ac2-ac3-accepted-20261207t1830z"
LABELS = ("AC1", "AC2", "AC3")


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _statements(contract: dict[str, Any]) -> dict[str, str]:
    return {
        a["id"]: str(a["statement"])
        for requirement in contract["requirements"]
        for a in requirement["acceptance"]
    }


def test_contract_declares_every_live_label() -> None:
    assert set(_statements(_load())) == set(LABELS)


@pytest.mark.parametrize("label", LABELS)
def test_each_label_has_one_record_pinned_to_its_statement(label: str) -> None:
    contract = _load()
    records = [
        r
        for r in contract["context"]["ac_binding_provenance"][ACCEPTED_ITEM]
        if r["label"] == label
    ]
    assert len(records) == 1
    assert records[0]["criterion_hash"] == criterion_hash(_statements(contract)[label])
    assert records[0]["accepted_by"] != records[0]["proposed_by"]


def test_the_accepted_item_binds_every_label() -> None:
    item = next(i for i in _load()["dod_evidence"] if i["id"] == ACCEPTED_ITEM)
    assert item["binds_ac"] == list(LABELS)


def test_a_wrong_pin_is_found() -> None:
    assert criterion_hash("AC1: one") != criterion_hash("AC1: two")
