# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Name what the consumer groups of a command topic say about a missing terminal."""

from __future__ import annotations

from typing import Any, Literal

ConsumerReason = Literal[
    "no_consumer_for_topic",
    "consumer_present_no_terminal",
    "consumer_group_rebalancing",
]


def consumer_reason(count: int, rebalancing: str) -> ConsumerReason:
    """A group that is not stable answers nothing until it settles: evidence, not a failed read."""
    if rebalancing:
        return "consumer_group_rebalancing"
    return "consumer_present_no_terminal" if count else "no_consumer_for_topic"


def members_on_topic(description: Any, physical_topic: str) -> int:
    """How many members of one described group are assigned the exact physical topic."""
    return sum(
        any(p.topic == physical_topic for p in m.assignment.topic_partitions)
        for m in description.members
    )
