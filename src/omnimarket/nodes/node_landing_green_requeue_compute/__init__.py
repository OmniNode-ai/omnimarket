# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Landing green requeue compute: a green head the merge queue dropped is re-admitted with no fix worker.

``HandlerLandingGreenRequeue.handle(ModelLandingGreenRequeueRequest) -> ModelLandingGreenRequeueResult`` (definition-B).
"""

from omnimarket.nodes.node_landing_green_requeue_compute.handlers.handler_landing_green_requeue import (
    HandlerLandingGreenRequeue,
)


class NodeLandingGreenRequeueCompute(HandlerLandingGreenRequeue):
    """ONEX entry-point wrapper for HandlerLandingGreenRequeue."""


__all__ = ["HandlerLandingGreenRequeue", "NodeLandingGreenRequeueCompute"]
