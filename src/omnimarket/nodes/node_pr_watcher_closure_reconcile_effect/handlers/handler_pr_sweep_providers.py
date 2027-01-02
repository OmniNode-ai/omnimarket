# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Register the three providers of the pull request sweep, and run as its domain plugin (OMN-28672).

Which class fills which slot is declared in the orchestrator's ``plugin.py``;
this handler imports no other handler. It lives in this node, which subscribes
to no topic, because the merged-state reader is this node's. Building opens no connection and reads no
credential.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.runtime.model_domain_plugin_result import (
    ModelDomainPluginResult,
)

from omnimarket.protocols.protocol_pr_sweep_batched_read import (
    ProtocolPrSweepBatchedRead,
)
from omnimarket.protocols.protocol_pr_sweep_conclusion import (
    ProtocolPrSweepConclusion,
)
from omnimarket.protocols.protocol_pr_sweep_merged_reader import (
    ProtocolPrSweepMergedReader,
)

if TYPE_CHECKING:
    from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig

_NAME = "pr_sweep_providers"


class HandlerPrSweepProviders:
    """One place registers the reader, the batched read over it and the conclusion."""

    # The classes that fill the slots, declared by the plugin's subclass.
    batched_provider: ClassVar[type]
    conclusion_provider: ClassVar[type]
    live_reader: ClassVar[type]
    bind_bus: ClassVar[staticmethod[[], EventBusInmemory]]

    async def handle(
        self,
        container: ModelONEXContainer,
        *,
        merged_reader: ProtocolPrSweepMergedReader,
    ) -> None:
        registry = container.service_registry
        if registry is None:
            raise RuntimeError("the container has no service registry")
        reader_key: type[object] = ProtocolPrSweepMergedReader
        batched_key: type[object] = ProtocolPrSweepBatchedRead
        conclusion_key: type[object] = ProtocolPrSweepConclusion
        await registry.register_instance(reader_key, merged_reader)
        await registry.register_instance(batched_key, self.batched_provider(container))
        await registry.register_instance(conclusion_key, self.conclusion_provider())

    async def bind_run(self) -> tuple[EventBusInmemory, ModelONEXContainer]:
        """A started bus and a container over the live reader, for a run outside the runtime."""
        bus = self.bind_bus()
        await bus.start()
        container = ModelONEXContainer()
        await self.handle(container, merged_reader=self.live_reader())
        return bus, container

    @property
    def plugin_id(self) -> str:
        return _NAME

    @property
    def display_name(self) -> str:
        return "PR Sweep Providers"

    def should_activate(self, _config: ModelDomainPluginConfig) -> bool:
        return True

    async def initialize(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=_NAME, success=True, message="nothing to open"
        )

    async def wire_handlers(
        self, config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        if config.container.service_registry is None:
            return ModelDomainPluginResult.skipped(
                plugin_id=_NAME, reason="ServiceRegistry not available"
            )
        await self.handle(config.container, merged_reader=self.live_reader())
        return ModelDomainPluginResult(
            plugin_id=_NAME,
            success=True,
            message="pull request sweep providers registered",
            services_registered=[
                ProtocolPrSweepMergedReader.__name__,
                ProtocolPrSweepBatchedRead.__name__,
                ProtocolPrSweepConclusion.__name__,
            ],
        )

    async def wire_dispatchers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=_NAME, success=True, message="no dispatcher"
        )

    async def start_consumers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult.skipped(
            plugin_id=_NAME, reason="provider-only plugin; no subscriptions"
        )

    async def shutdown(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        return ModelDomainPluginResult(
            plugin_id=_NAME, success=True, message="nothing to close"
        )


__all__ = ["HandlerPrSweepProviders"]
