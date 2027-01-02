# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one-open-claim decision (OMN-28694): rows the rule names, answered by hand."""

from __future__ import annotations

from typing import Any

import pytest

from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_adapter import (
    decide,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_fact,
    closing_fact,
)

pytestmark = pytest.mark.unit

_TABLE: dict[str, tuple[list[dict[str, Any]], str, bool, str, tuple[str, ...]]] = {
    "empty_history_accepts": ([], "r1", True, "accept", ()),
    "an_open_claim_refuses": ([claim_fact(1, "r1")], "r2", True, "refuse", ("r1",)),
    "a_later_closing_row_frees_the_name": (
        [claim_fact(1, "r1"), closing_fact(2, 1, "r1")],
        "r2",
        True,
        "accept",
        (),
    ),
    "a_closing_row_that_stands_earlier_frees_nothing": (
        [closing_fact(1, 2, "r1"), claim_fact(2, "r1")],
        "r2",
        True,
        "refuse",
        ("r1",),
    ),
    "the_asked_run_being_open_is_refused": (
        [claim_fact(1, "r1")],
        "r1",
        True,
        "refuse",
        ("r1",),
    ),
    "an_unread_history_refuses": ([], "r1", False, "refuse", ()),
    "two_open_claims_are_named_in_order": (
        [claim_fact(1, "r1"), claim_fact(2, "r2")],
        "r3",
        True,
        "refuse",
        ("r1", "r2"),
    ),
    "a_child_claim_does_not_hold_the_name": (
        [claim_fact(1, "r1", child=True)],
        "r2",
        True,
        "accept",
        (),
    ),
}


@pytest.mark.parametrize("name", list(_TABLE))
def test_one_open_claim_per_lane_decision(name: str) -> None:
    rows, asked, read, verdict, outstanding = _TABLE[name]
    assert decide(rows, asked, read) == (verdict, outstanding)
