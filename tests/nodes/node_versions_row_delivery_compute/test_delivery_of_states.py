# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_versions_row_delivery_compute: the eight delivery states and which missing thing is named first (OMN-28582)."""

from __future__ import annotations

from itertools import combinations
from typing import Any

import pytest

from omnimarket.enums.enum_versions_row_delivery import DeliveryState
from omnimarket.models.model_versions_row_delivery import (
    Delivery,
    DeliveryFacts,
    ModelVersionsRowDeliveryComputeRequest,
)
from omnimarket.nodes.node_versions_row_delivery_compute.handlers.handler_versions_row_delivery_compute import (
    HandlerVersionsRowDeliveryCompute,
)

pytestmark = pytest.mark.unit

ASKED = "6f1f2b7e-5d0c-5c3e-9a1d-0f6a2c9b4e11"

_ACCEPTED: dict[str, Any] = {
    "report_code": 0,
    "row_present": True,
    "command_present": True,
    "host_present": True,
    "receipt_status": "accepted",
    "append_message": "appended",
    "asked_id": ASKED,
    "receipt_id": ASKED,
    "ended": "exit",
}

# What each missing thing changes, in the order the rules look for it.
_MISSING: tuple[tuple[dict[str, Any], str], ...] = (
    ({"report_code": 2}, "not_attempted"),
    ({"row_present": False}, "no_version_lines"),
    ({"command_present": False}, "no_command"),
    ({"host_present": False}, "no_host_name"),
    ({"receipt_status": None, "receipt_id": None}, "unknown_outcome"),
)


def _decide(**changed: Any) -> Delivery:
    facts = DeliveryFacts(**(_ACCEPTED | changed))
    request = ModelVersionsRowDeliveryComputeRequest(facts=facts)
    return HandlerVersionsRowDeliveryCompute().handle(request).delivery_of


@pytest.mark.parametrize(
    ("changed", "state", "delivered"),
    [
        ({}, "accepted", True),
        ({"receipt_status": "duplicate"}, "duplicate", True),
        ({"receipt_status": "refused"}, "refused", False),
        ({"receipt_status": "spooled"}, "unknown_outcome", False),
        *((changed, state, False) for changed, state in _MISSING[:4]),
    ],
)
def test_each_of_the_eight_states(
    changed: dict[str, Any], state: str, delivered: bool
) -> None:
    delivery = _decide(**changed)
    assert delivery.state is DeliveryState(state)
    assert delivery.delivered is delivered
    assert delivery.reason


@pytest.mark.parametrize(("earlier", "later"), list(combinations(range(5), 2)))
def test_of_two_missing_things_the_earlier_rule_is_named(
    earlier: int, later: int
) -> None:
    first, state = _MISSING[earlier]
    delivery = _decide(**(_MISSING[later][0] | first))
    assert delivery.state is DeliveryState(state)
    assert delivery.delivered is False


@pytest.mark.parametrize("ended", ["exit", "time_limit"])
@pytest.mark.parametrize(
    ("word", "state"),
    [("accepted", "accepted"), ("duplicate", "duplicate"), ("refused", "refused")],
)
def test_how_the_command_ended_never_changes_the_state(
    ended: str, word: str, state: str
) -> None:
    assert _decide(receipt_status=word, ended=ended).state is DeliveryState(state)


def test_without_an_answer_the_reason_says_how_the_command_ended() -> None:
    delivery = _decide(
        receipt_status=None,
        receipt_id=None,
        ended="time_limit",
        append_message="half a line",
    )
    assert delivery.state is DeliveryState.UNKNOWN_OUTCOME
    assert "time_limit" in delivery.reason
    assert "half a line" in delivery.reason


def test_a_refusal_keeps_the_whole_message() -> None:
    message = "refused: " + "x" * 1900 + " end-mark"
    delivery = _decide(receipt_status="refused", append_message=message)
    assert message in delivery.reason


def test_an_unknown_status_word_is_in_the_reason() -> None:
    delivery = _decide(receipt_status="held-back", append_message="later")
    assert delivery.state is DeliveryState.UNKNOWN_OUTCOME
    assert "held-back" in delivery.reason
    assert "later" in delivery.reason


def test_matching_text_that_is_no_uuid_is_not_an_answer_to_this_run() -> None:
    delivery = _decide(asked_id="not-an-id", receipt_id="not-an-id")
    assert delivery.state is DeliveryState.UNKNOWN_OUTCOME
    assert delivery.delivered is False
