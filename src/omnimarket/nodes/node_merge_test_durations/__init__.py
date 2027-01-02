# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Test-shard ordering compute: pytest collects in folder order, starts longest first."""

from omnimarket.nodes.node_merge_test_durations.handlers.handler_merge_test_durations import (
    HandlerMergeTestDurations,
)


class NodeMergeTestDurations(HandlerMergeTestDurations):
    """The node class the runtime loads; the handler carries the decision."""


__all__ = ["HandlerMergeTestDurations", "NodeMergeTestDurations"]
