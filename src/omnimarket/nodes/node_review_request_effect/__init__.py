# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Review request effect node: asks the reviewing teammate for each PR head that needs a person."""

from omnimarket.nodes.node_review_request_effect.handlers.handler_review_request import (
    HandlerReviewRequest,
)


class NodeReviewRequestEffect(HandlerReviewRequest):
    """ONEX entrypoint for the automatic review and approval requests."""


__all__ = ["HandlerReviewRequest", "NodeReviewRequestEffect"]
