# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the terminal handler from the node's overlay document; nothing environment-specific is in code."""

from __future__ import annotations

from omnimarket.handlers.lazy_kafka_bus_provider import LazyKafkaBusProvider
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.container.container_gateway_workflow_terminal import (
    build_gateway_workflow_terminal,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.publisher_dead_letter import (
    KafkaDeadLetterPublisher,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.store_postgres import (
    GatewayTerminalPostgresPool,
    PostgresGatewayTerminalStore,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_gateway_terminal_overlay import (
    ModelGatewayTerminalOverlay,
)

OVERLAY_ID = "node_gateway_workflow_terminal_effect"


def build_ports_from_overlay() -> tuple[
    PostgresGatewayTerminalStore, KafkaDeadLetterPublisher
]:
    """Load overlay.yaml and return the Postgres store and the Kafka dead-letter publisher."""
    overlay = load_store_setting(OVERLAY_ID, ModelGatewayTerminalOverlay)
    database = overlay.database
    pool = GatewayTerminalPostgresPool(
        secret_resolver_config_path=database.secret_resolver_config_path,
        dsn_secret=database.dsn_logical_name,
        max_size=database.pool_max_size,
        query_timeout_seconds=database.query_timeout_seconds,
    )
    return (
        PostgresGatewayTerminalStore(pool),
        KafkaDeadLetterPublisher(
            bus_provider=LazyKafkaBusProvider(
                bootstrap_servers_env=overlay.broker_bootstrap_servers_env
            ),
            timeout_seconds=overlay.publish_timeout_seconds,
        ),
    )


def build_handler_from_overlay() -> HandlerGatewayWorkflowTerminal:
    """A handler over the overlay's ports, for a caller that wants them built up front."""
    store, dead_letter = build_ports_from_overlay()
    return build_gateway_workflow_terminal(store, dead_letter)


__all__: list[str] = [
    "OVERLAY_ID",
    "build_handler_from_overlay",
    "build_ports_from_overlay",
]
