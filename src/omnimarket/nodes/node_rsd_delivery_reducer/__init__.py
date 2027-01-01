# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_delivery_reducer: one-pass delivery decision, no topics (OMN-26706)."""

from omnimarket.nodes.node_rsd_delivery_reducer.handlers.handler_rsd_delivery_reducer import (
    HandlerRsdDeliveryReducer,
    load_delivery_machine,
    reduce_delivery,
)

__all__ = [
    "HandlerRsdDeliveryReducer",
    "NodeRsdDeliveryReducer",
    "load_delivery_machine",
    "reduce_delivery",
]


class NodeRsdDeliveryReducer(HandlerRsdDeliveryReducer):
    """ONEX entry-point wrapper for HandlerRsdDeliveryReducer."""
