# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070 AC34: the retirement item is pinned to the live text of its criterion.

This file reads an item that is absent at the merge base, so the check fails there.
"""

from __future__ import annotations

import pytest

from omnimarket.occ_contract_pin import criterion_hash
from tests.ci.test_omn25070_contract_matches_ticket_criteria import (
    AC34,
    _contract,
    _items,
)

pytestmark = pytest.mark.unit


RETIREMENT_ITEM = "dod-omn25070-ac42-retirement"


def test_ac34_is_pinned_to_its_live_text() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == RETIREMENT_ITEM)
    records = {r["label"]: r["criterion_hash"] for r in item["ac_bindings"]}
    assert records == {"AC34": criterion_hash(AC34)}
    assert item["binds_ac"] == ["AC34"]
    retired = item["supersedes_ac_binding"]
    assert [(r["item"], r["label"]) for r in retired] == [
        ("dod-omn25070-prrp-snapshot-store", "AC42")
    ]
