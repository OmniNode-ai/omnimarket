# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Landing bus tick node: one landing tick served from a bus request by the host that takes its lease."""

from pathlib import Path

from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_bus_tick import (
    HandlerPrLandingBusTick,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_tick_state import (
    HandlerPrLandingTickState,
)


class NodePrLandingBusTickEffect(HandlerPrLandingBusTick):
    """ONEX entry-point wrapper for HandlerPrLandingBusTick."""

    contract_path = Path(__file__).with_name("contract.yaml")


__all__ = [
    "HandlerPrLandingBusTick",
    "HandlerPrLandingTickState",
    "NodePrLandingBusTickEffect",
]
