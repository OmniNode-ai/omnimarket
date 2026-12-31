# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28851 AC1: the node's own typed surface answers the old-red rule.

The handler is built with no arguments, the way its two callers build it, and answers through
both its canonical ``handle`` request and the protocol method the callers inject. The two
shapes are the recorded ones of 2026-12-31 08:36Z (check names and end times real, start times
made up because the pending runs' starts were not stored).
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_red_answer_compute import NodeRedAnswerCompute
from omnimarket.nodes.node_red_answer_compute.handlers.handler_red_answer_compute import (
    HandlerRedAnswerCompute,
)
from omnimarket.nodes.node_red_answer_compute.models.model_red_answer_compute import (
    ModelRedAnswerComputeRequest,
)
from omnimarket.protocols.protocol_red_answer import ProtocolRedAnswer

pytestmark = pytest.mark.unit

OLD_RED_END = "2026-12-31T05:38:54Z"  # recorded: CI Summary, failure
SIBLING_RED_END = (
    "2026-12-31T08:22:45Z"  # recorded: repo-evidence / dod-verify, failure
)
LATER_PENDING_START = "2026-12-31T08:32:00Z"  # made up: the start was not stored
SIBLING_PENDING_START = (
    "2026-12-31T08:21:30Z"  # made up; its higher run number decides nothing
)


def test_handle_answers_an_old_red_with_a_later_pending_run() -> None:
    result = HandlerRedAnswerCompute().handle(
        ModelRedAnswerComputeRequest(
            red_end=OLD_RED_END, pending_starts=(LATER_PENDING_START,)
        )
    )
    assert result.red_answered_by_later_pending is True


def test_handle_keeps_a_sibling_red_of_the_same_push_failing() -> None:
    result = HandlerRedAnswerCompute().handle(
        ModelRedAnswerComputeRequest(
            red_end=SIBLING_RED_END, pending_starts=(SIBLING_PENDING_START,)
        )
    )
    assert result.red_answered_by_later_pending is False


def test_default_resolution_answers_through_the_protocol() -> None:
    node: ProtocolRedAnswer = NodeRedAnswerCompute()
    assert node.red_answered_by_later_pending(OLD_RED_END, ()) is False
    answered = node.red_answered_by_later_pending(
        OLD_RED_END, ("", LATER_PENDING_START)
    )
    assert answered is True


def test_equal_times_and_missing_times_answer_no() -> None:
    node = NodeRedAnswerCompute()
    assert node.red_answered_by_later_pending(OLD_RED_END, (OLD_RED_END,)) is False
    assert node.red_answered_by_later_pending("", (LATER_PENDING_START,)) is False
    assert node.red_answered_by_later_pending(OLD_RED_END, ("",)) is False
    assert node.red_answered_by_later_pending("not a time", ("also not",)) is False
