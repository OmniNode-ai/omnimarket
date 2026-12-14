# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Domain plugin that puts the bus record reader in the runtime's container.

The kernel discovers it from the ``onex.domain_plugins`` entry-point group and hands it the boot container and the event
bus it built. A node that reads the bus by position declares ``ProtocolBusRecordReader`` in its contract's dependencies
and receives this instance; it builds no client of its own.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from omnibase_core.models.runtime.model_domain_plugin_result import (
    ModelDomainPluginResult,
)

from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

if TYPE_CHECKING:
    from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig

logger = logging.getLogger(__name__)

PLUGIN_ID = "bus_record_reader"  # string-id-ok: plugin id, not a UUID


class PluginBusRecordReader:
    """Registers ``ProtocolBusRecordReader`` over the runtime's own event bus; opens no connection."""

    @property
    def plugin_id(self) -> str:
        return PLUGIN_ID

    @property
    def display_name(self) -> str:
        return "Bus Record Reader"

    def should_activate(self, _config: ModelDomainPluginConfig) -> bool:
        return True

    async def initialize(  # NOSONAR S7503: protocol-required async
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=PLUGIN_ID, success=True, message="nothing to open"
        )

    async def wire_handlers(
        self, config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        registry = config.container.service_registry
        if registry is None:
            return ModelDomainPluginResult.skipped(
                plugin_id=PLUGIN_ID, reason="ServiceRegistry not available"
            )
        reader = bind_bus_record_reader(config.event_bus)
        await registry.register_instance(
            ProtocolBusRecordReader,  # type: ignore[type-abstract]  # Protocol used as DI key
            reader,
        )
        logger.info(
            "Registered %s as ProtocolBusRecordReader (correlation_id=%s)",
            type(reader).__name__,
            config.correlation_id,
        )
        return ModelDomainPluginResult(
            plugin_id=PLUGIN_ID,
            success=True,
            message=f"{type(reader).__name__} registered",
            services_registered=[ProtocolBusRecordReader.__name__],
        )

    async def wire_dispatchers(  # NOSONAR S7503: protocol-required async
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult.skipped(
            plugin_id=PLUGIN_ID, reason="provider only"
        )

    async def start_consumers(  # NOSONAR S7503: protocol-required async
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult.skipped(
            plugin_id=PLUGIN_ID, reason="provider only"
        )

    async def shutdown(  # NOSONAR S7503: protocol-required async
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=PLUGIN_ID, success=True, message="nothing to close"
        )


__all__ = ["PLUGIN_ID", "PluginBusRecordReader"]
