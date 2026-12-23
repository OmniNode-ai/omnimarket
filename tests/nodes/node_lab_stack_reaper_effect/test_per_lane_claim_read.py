# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reaper judges claims per stack lane, never by a peer lane's rows."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.lab_stack_claim_read import (
    lane_claim_rows,
)

from .test_lab_stack_reaper_effect import TICKET_A, TICKET_B, A, B, row

pytestmark = pytest.mark.unit

OWN = [row("CLAIM"), row("TERMINAL", B, closes=A)]


def test_only_the_judged_lanes_rows_are_folded() -> None:
    peers = [row("CLAIM", lane=f"peer{n}") for n in range(50)]
    assert lane_claim_rows([*peers, *OWN], ["WORKER"]) == OWN


def test_a_lane_that_claimed_a_judged_ticket_is_folded_too() -> None:
    other = row("CLAIM", lane="other").replace(TICKET_A, TICKET_B)
    assert lane_claim_rows([*OWN, other], (), [TICKET_B]) == [other]


def test_no_lane_and_no_ticket_folds_nothing() -> None:
    assert lane_claim_rows(OWN, ()) == []
