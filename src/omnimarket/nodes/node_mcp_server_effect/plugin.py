# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Domain plugin that puts the MCP server's registry reader in the runtime's container.

The /mcp mount declares ``inject_dependencies``, so the runtime resolves every protocol in the
contract's ``dependencies`` before it calls the factory, and a missing one fails the boot. The
event bus is registered by the kernel itself; the registry reader is registered here, built by
the factory the contract names. Building it opens no connection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from omnibase_core.models.runtime.model_domain_plugin_result import (
    ModelDomainPluginResult,
)

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_factory,
)
from omnimarket.nodes.node_mcp_server_effect.ports.protocol_mcp_registry_reader import (
    ProtocolMcpRegistryReader,
)

if TYPE_CHECKING:
    from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig

PACKAGE = "omnimarket.nodes.node_mcp_server_effect"
PLUGIN_ID = "mcp_registry_reader"


class PluginMcpRegistryReader:
    """Registers ``ProtocolMcpRegistryReader``; wires no dispatcher and no consumer."""

    @property
    def plugin_id(self) -> str:
        return PLUGIN_ID

    @property
    def display_name(self) -> str:
        return "MCP Registry Reader"

    def should_activate(self, _config: ModelDomainPluginConfig) -> bool:
        return True

    async def initialize(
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
        # A Protocol is the container's DI key and is never instantiated; typing the key as a
        # plain class object keeps the abstract-type check out of the way.
        interface: type[object] = ProtocolMcpRegistryReader
        await registry.register_instance(
            interface, packaged_factory(PACKAGE, "config", "registry_factory")()
        )
        return ModelDomainPluginResult(
            plugin_id=PLUGIN_ID,
            success=True,
            message="registry reader registered",
            services_registered=[ProtocolMcpRegistryReader.__name__],
        )

    async def wire_dispatchers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=PLUGIN_ID, success=True, message="no dispatcher"
        )

    async def start_consumers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=PLUGIN_ID, success=True, message="no consumer"
        )

    async def shutdown(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=PLUGIN_ID, success=True, message="nothing to close"
        )
