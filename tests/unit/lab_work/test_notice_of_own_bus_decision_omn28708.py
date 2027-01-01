# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decision ``notice_uses``: which capacity notices a lab caller may use (OMN-28708)."""

from __future__ import annotations

import importlib
from typing import Any

import pytest

MODULE = "omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_notice_uses"

# A notice is (host, lane words).
OWN = ("host-a", ("bus-one",))
FOREIGN = ("host-a", ("bus-two",))
UNMARKED = ("host-a", ())
ELSEWHERE = ("host-b", ())
EVERY = [OWN, FOREIGN, UNMARKED]


def decide(
    own_lane: str | None, wait_asked: bool, notices: list[tuple[str, tuple[str, ...]]]
) -> tuple[list[bool], bool]:
    module = importlib.import_module(MODULE)
    request: Any = module.ModelLabNoticeUsesRequest(
        own_lane=own_lane,
        wait_asked=wait_asked,
        notices=tuple(
            module.ModelLabNotice(
                host=host,
                tools=("git", *(f"bus-lane:{lane}" for lane in lanes), "uv"),
            )
            for host, lanes in notices
        ),
    )
    answer = module.HandlerLabNoticeUses().handle(request).notice_uses
    return list(answer.uses), answer.wait_allowed


#: name: (own_lane, wait_asked, notices, uses, wait_allowed)
TABLE: dict[str, tuple[str | None, bool, list[Any], list[bool], bool]] = {
    "own": ("bus-one", False, [OWN], [True], False),
    "own_waiting": ("bus-one", True, [OWN], [True], True),
    "foreign": ("bus-one", False, [FOREIGN], [False], False),
    "foreign_waiting": ("bus-one", True, [FOREIGN], [False], False),
    "unmarked": ("bus-one", False, [UNMARKED], [True], False),
    "unmarked_waiting_no_own": ("bus-one", True, [UNMARKED], [True], False),
    "unmarked_then_own": ("bus-one", False, [UNMARKED, OWN], [False, True], False),
    "own_then_unmarked": ("bus-one", False, [OWN, UNMARKED], [True, False], False),
    "unmarked_of_other_host": ("bus-one", False, [OWN, ELSEWHERE], [True, True], False),
    "waiting_drops_unmarked": ("bus-one", True, [OWN, ELSEWHERE], [True, False], True),
    "two_words_one_own": (
        "bus-one",
        True,
        [("host-a", ("bus-one", "bus-two"))],
        [False],
        False,
    ),
    "own_word_twice": (
        "bus-one",
        False,
        [("host-a", ("bus-one", "bus-one"))],
        [False],
        False,
    ),
    "empty_word": ("bus-one", False, [("host-a", ("",))], [False], False),
    "longer_word": ("bus-one", False, [("host-a", ("bus-one-2",))], [False], False),
    "shorter_word": ("bus-one-2", False, [OWN], [False], False),
    "caller_on_the_other": ("bus-two", False, [OWN, FOREIGN], [False, True], False),
    "no_notices": ("bus-one", True, [], [], False),
    "no_lane": (None, True, EVERY, [True, True, True], False),
    "empty_lane": ("", True, EVERY, [True, True, True], False),
    "blank_lane": ("   ", True, EVERY, [True, True, True], False),
}


@pytest.mark.parametrize("case", list(TABLE))
def test_the_table_of_the_decision(case: str) -> None:
    own_lane, wait_asked, notices, uses, wait_allowed = TABLE[case]
    assert decide(own_lane, wait_asked, notices) == (uses, wait_allowed)
