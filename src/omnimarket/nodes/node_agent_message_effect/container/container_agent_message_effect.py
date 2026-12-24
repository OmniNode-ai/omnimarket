# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding factories for node_agent_message_effect.

Both operations dial the broker this node's contract overlay declares (``event_bus``, resolved by
``resolve_dialable_broker``), never ``KAFKA_BOOTSTRAP_SERVERS``. The publish adapter and the Kafka bus
construction are the work-ledger emit node's, called with this node's name; the read takes only that bus's
connection settings, for a consumer that joins no group. A node with no declaration
raises ``NodeBrokerResolutionError``, which the handler answers as a typed ``broker_not_declared``.
"""

from __future__ import annotations

import os
from typing import Final, cast

from omnimarket.handlers.bus_binding.node_broker import (
    NodeBrokerResolutionError,
    resolve_dialable_broker,
)
from omnimarket.handlers.bus_record_reader_kafka import (
    KafkaBusRecordReader,
    ProtocolOffsetConsumer,
)
from omnimarket.models.bus_binding.model_node_broker import ModelNodeBroker
from omnimarket.nodes.node_agent_message_effect.adapters.adapter_settings_store_agent_directory import (
    SettingsStoreAgentDirectory,
)
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_work_ledger_emit_effect.container.container_work_ledger_emit_effect import (
    SPOOL_ONLY_ENV,
    SPOOL_ONLY_TRUE,
    DeclaredBrokerPublisher,
    declared_kafka_bus,
)

NODE_NAME: Final[str] = "node_agent_message_effect"


def resolve_declared_broker(_caller: str = NODE_NAME) -> ModelNodeBroker:
    """This node's declared broker, whatever node name the shared publisher passes."""
    return resolve_dialable_broker(NODE_NAME)


def declared_login_principal() -> str | None:
    """The broker principal this login authenticates as (the declared broker's SASL user), or None when there is none."""
    try:
        return resolve_declared_broker().sasl_username
    except NodeBrokerResolutionError:
        return None


def create_directory() -> SettingsStoreAgentDirectory:
    """The sender registry, signing keys and cutover flag, read from the settings store the host declares."""
    from omnimarket.handlers.delegation_scenario_settings import (
        SecretStoreSettingsReader,
    )
    from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
        load_contract,
    )

    layout = load_contract()["message_contract"]["settings_store"]
    return SettingsStoreAgentDirectory(
        SecretStoreSettingsReader(reuse_login=True), layout
    )


def create_emitter() -> HandlerEventEmitEffect:
    """The emit effect bound to the declared broker, or spool-only when the host declares so."""
    if os.environ.get(SPOOL_ONLY_ENV, "").strip().lower() in SPOOL_ONLY_TRUE:
        return HandlerEventEmitEffect()
    return HandlerEventEmitEffect(
        publish_adapter=DeclaredBrokerPublisher(broker=resolve_declared_broker)
    )


class DeclaredKafkaReadBus:
    """The read side: the declared broker's topic read by offset, with no consumer group and nothing committed."""

    def __init__(self, reader: KafkaBusRecordReader) -> None:
        self._reader = reader

    async def read_to_end(self, topic: str) -> list[bytes]:
        return [record.value for record in await self._reader.read_to_end(topic)]


def create_bus() -> DeclaredKafkaReadBus:
    """The read bus for the declared broker; raises ``NodeBrokerResolutionError`` when none is declared."""
    from omnibase_infra.event_bus.kafka_transport import create_offset_consumer

    config = declared_kafka_bus(resolve_declared_broker()).config

    def consumer() -> ProtocolOffsetConsumer:
        return cast("ProtocolOffsetConsumer", create_offset_consumer(config))

    return DeclaredKafkaReadBus(KafkaBusRecordReader(consumer))


__all__: list[str] = [
    "NODE_NAME",
    "DeclaredKafkaReadBus",
    "create_bus",
    "create_directory",
    "create_emitter",
    "declared_login_principal",
    "resolve_declared_broker",
]
