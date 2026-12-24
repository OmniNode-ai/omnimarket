# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that binds the gateway terminal handler to its ports."""

from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.publisher_dead_letter import (
    KafkaDeadLetterPublisher,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.store_postgres import (
    PostgresGatewayTerminalStore,
)


def build_gateway_workflow_terminal(
    store: PostgresGatewayTerminalStore, dead_letter: KafkaDeadLetterPublisher
) -> HandlerGatewayWorkflowTerminal:
    """The terminal handler over the given ports."""
    return HandlerGatewayWorkflowTerminal(store, dead_letter)
