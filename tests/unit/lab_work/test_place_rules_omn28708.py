# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three decisions of the place-taken answer, one changed fact at a time (OMN-28708)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.model_lab_place_admission import (
    ModelNodeLabPlaceAdmissionRequest,
)
from omnimarket.models.model_lab_start_now_token import ModelNodeLabStartNowTokenRequest
from omnimarket.models.model_lab_unit_ask_again import ModelNodeLabUnitAskAgainRequest
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerNodeLabPlaceAdmission,
    HandlerNodeLabStartNowToken,
    HandlerNodeLabUnitAskAgain,
)

pytestmark = pytest.mark.unit

FREE_PLACE: dict[str, Any] = {
    "asks_start_now": True,
    "kept": "none",
    "token_is_this_process": True,
    "places_taken": 0,
    "max_units": 2,
    "published": True,
    "published_max_units": 2,
    "published_refusal": "",
}


@pytest.mark.parametrize(
    ("changed", "verdict"),
    [
        ({}, "pass"),
        ({"places_taken": 1}, "pass"),
        ({"places_taken": 2}, "refuse_taken"),
        ({"places_taken": 1, "max_units": 1}, "refuse_taken"),
        ({"places_taken": 1, "published_max_units": 1}, "refuse_taken"),
        ({"published": False}, "refuse_taken"),
        ({"published_refusal": "swapping"}, "refuse_taken"),
        ({"token_is_this_process": False}, "refuse_unknown"),
        ({"token_is_this_process": False, "places_taken": 2}, "refuse_unknown"),
        ({"kept": "passed", "token_is_this_process": False}, "ignore"),
        ({"kept": "refused_taken", "token_is_this_process": False}, "repeat"),
        ({"kept": "refused_unknown"}, "repeat"),
        ({"asks_start_now": False, "places_taken": 9, "published": False}, "pass"),
    ],
)
def test_lab_unit_waits_for_a_place_admission(
    changed: dict[str, Any], verdict: str
) -> None:
    request = ModelNodeLabPlaceAdmissionRequest.model_validate(
        {**FREE_PLACE, **changed}
    )
    assert HandlerNodeLabPlaceAdmission().handle(request).verdict.value == verdict


TAKEN: dict[str, Any] = {
    "sent_start_now": "token",
    "on_completed_topic": True,
    "unit_sent": "u1",
    "unit_answered": "u1",
    "host_sent": "a",
    "target_answered": "a",
    "host_answered": "a",
    "status": "refused",
    "refusal": "place_taken",
    "exit_code": None,
}


@pytest.mark.parametrize(
    "changed",
    [
        {"sent_start_now": None},
        {"on_completed_topic": False},
        {"unit_answered": "u2"},
        {"target_answered": "b"},
        {"host_answered": "b"},
        {"status": "infra_error"},
        {"refusal": None},
        {"refusal": "unknown_before_restart"},
        {"exit_code": 0},
    ],
)
def test_lab_unit_wait_changes_nothing_else_unless_every_fact_says_taken(
    changed: dict[str, Any],
) -> None:
    rule = HandlerNodeLabUnitAskAgain()
    whole = ModelNodeLabUnitAskAgainRequest.model_validate(TAKEN)
    assert rule.handle(whole).ask_again is True
    request = ModelNodeLabUnitAskAgainRequest.model_validate({**TAKEN, **changed})
    assert rule.handle(request).ask_again is False


@pytest.mark.parametrize(
    ("wait", "tools", "token"),
    [
        (10, ("git", "start-now:t1", "start-now:t2"), "t1"),
        (10, ("git", "uv"), None),
        (10, ("start-now:",), None),
        (None, ("start-now:t1",), None),
        (0, ("start-now:t1",), None),
        (-1, ("start-now:t1",), None),
    ],
)
def test_lab_unit_waits_for_a_place_only_with_a_token_when_asked(
    wait: int | None, tools: tuple[str, ...], token: str | None
) -> None:
    request = ModelNodeLabStartNowTokenRequest(wait_asked=wait, host_tools=tools)
    assert HandlerNodeLabStartNowToken().handle(request).token == token
