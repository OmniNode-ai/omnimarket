# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070 AC34: the uninstall item is pinned to the live text of its criterion.

This file is new with the item that binds it, so it is absent at the merge base and
the item's check fails there.
"""

from __future__ import annotations

import pytest

from omnimarket.occ_contract_pin import criterion_hash
from tests.ci.test_omn25070_contract_matches_ticket_criteria import (
    AC34,
    UNINSTALL_ITEM,
    _contract,
    _items,
)

pytestmark = pytest.mark.unit


def test_ac34_is_pinned_to_its_live_text() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == UNINSTALL_ITEM)
    records = {r["label"]: r["criterion_hash"] for r in item["ac_bindings"]}
    assert records == {"AC34": criterion_hash(AC34)}
    assert item["binds_ac"] == ["AC34"]
