# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-19609: contracts/OMN-19609.yaml declares AC1 to AC5 and pins each by hash.

The ticket was rewritten to the ledger publisher criteria after the contract bound the earlier AC1, so AC1
changed and AC2 to AC5 were added. Each label needs its own ac_bindings record pinned to the live text, so
these tests read the contract the way the acceptance gate does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "OMN-19609.yaml"
LIVE_PATH = Path(__file__).parent / "fixtures" / "omn19609_live_criteria.md"
ACCEPTED_ITEM = "dod-omn19609-ac1-ac5-accepted-20261207t1107z"
LABELS = ("AC1", "AC2", "AC3", "AC4", "AC5")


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


def _live() -> dict[str, str]:
    """The ticket's criterion lines, verbatim, from the fixture (a document, not code)."""
    text = LIVE_PATH.read_text(encoding="utf-8")
    return {
        line[6:9]: line[6:] for line in text.splitlines() if line.startswith("- [ ] AC")
    }


def _item(contract: dict[str, Any]) -> dict[str, Any]:
    return next(i for i in contract["dod_evidence"] if i["id"] == ACCEPTED_ITEM)


def test_contract_declares_every_live_label_once() -> None:
    contract = _load()
    ids = [a["id"] for r in contract["requirements"] for a in r["acceptance"]]
    assert sorted(ids) == list(LABELS)


@pytest.mark.parametrize("label", LABELS)
def test_each_label_has_one_record_pinned_to_its_statement(label: str) -> None:
    contract = _load()
    records = [r for r in _item(contract)["ac_bindings"] if r["label"] == label]
    assert len(records) == 1
    assert records[0]["criterion_hash"] == criterion_hash(_live()[label])
    assert (
        _statements(contract)[label].split(" -- ")[0] == _live()[label].split(" -- ")[0]
    )
    assert records[0]["accepted_by"] != records[0]["proposed_by"]


def test_the_accepted_item_binds_exactly_the_live_labels() -> None:
    assert _item(_load())["binds_ac"] == list(LABELS)


def test_a_moved_statement_no_longer_matches_its_pin() -> None:
    """Negative control: the pin is the hash of the exact text, so a reworded criterion differs."""
    contract = _load()
    record = next(r for r in _item(contract)["ac_bindings"] if r["label"] == "AC3")
    moved = _live()["AC3"].replace("no commit", "one commit")
    assert moved != _live()["AC3"]
    assert record["criterion_hash"] != criterion_hash(moved)
