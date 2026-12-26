# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publishes a second worker's lab reading of one ticket requirement (OMN-28328)."""

from omnimarket.nodes.node_criterion_reading_publish_effect.handlers import (
    HandlerCriterionReadingPublish,
)


class NodeCriterionReadingPublishEffect(HandlerCriterionReadingPublish):
    """ONEX entry point."""


__all__ = ["HandlerCriterionReadingPublish", "NodeCriterionReadingPublishEffect"]
