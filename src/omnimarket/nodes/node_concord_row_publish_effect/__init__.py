# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publishes each work and message row of a Concord store once, whole."""

from omnimarket.nodes.node_concord_row_publish_effect.handlers.handler_concord_row_publish import (
    HandlerConcordRowPublish,
)


class NodeConcordRowPublishEffect(HandlerConcordRowPublish):
    """ONEX entry point."""


__all__ = ["HandlerConcordRowPublish", "NodeConcordRowPublishEffect"]
