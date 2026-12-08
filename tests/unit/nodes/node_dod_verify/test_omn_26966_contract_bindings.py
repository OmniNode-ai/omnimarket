# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26966: this change's own contract carries no unaccepted binding.

A binding record is accepted by a second lane that re-runs the bound check, so a
contract that proposes one and names no acceptor is refused AC_BINDING_SELF_ACCEPTED
by the repo-evidence gate. The ticket's three criteria are each claimed through
``binds_ac`` on an item of their own instead, and no item proposes a record.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    self_accepted_bindings,
)

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "OMN-26966.yaml"


def _items() -> list[dict[str, object]]:
    return yaml.safe_load(_CONTRACT.read_text())["dod_evidence"]


def test_no_binding_record_is_left_unaccepted() -> None:
    assert self_accepted_bindings(_items()) == ()


def test_each_ticket_criterion_is_claimed_by_an_item_of_its_own() -> None:
    claimed = [
        item["binds_ac"]
        for item in _items()
        if item.get("id") in {"dod-omn26966-ac2-pin", "dod-omn26966-ac3-pin"}
    ]
    assert sorted(claimed) == [["AC2"], ["AC3"]]
