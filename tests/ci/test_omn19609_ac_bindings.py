# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-19609: contracts/OMN-19609.yaml declares AC1 to AC5 and pins each by hash.

The ticket was rewritten to the ledger publisher criteria after the contract bound the earlier AC1, so AC1
changed and AC2 to AC5 were added. Each label is bound by binds_ac, and its statement must match the live text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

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
def test_each_label_statement_matches_the_live_ticket_text(label: str) -> None:
    contract = _load()
    assert (
        _statements(contract)[label].split(" -- ")[0] == _live()[label].split(" -- ")[0]
    )


def test_the_accepted_item_binds_exactly_the_live_labels() -> None:
    assert _item(_load())["binds_ac"] == list(LABELS)


def test_the_accepted_item_carries_no_ac_bindings_record() -> None:
    """The repo evidence gate refuses ac_bindings on a repo contract item; binds_ac is the binding."""
    assert "ac_bindings" not in _item(_load())


def test_a_moved_statement_no_longer_matches_the_live_text() -> None:
    """Negative control: a reworded criterion differs from the live text."""
    moved = _live()["AC3"].replace("no commit", "one commit")
    assert moved != _live()["AC3"]
    assert _statements(_load())["AC3"].split(" -- ")[0] != moved.split(" -- ")[0]
