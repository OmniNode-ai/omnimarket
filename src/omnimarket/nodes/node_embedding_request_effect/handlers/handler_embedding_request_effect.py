# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Provider of ``ProtocolEmbeddingEffect`` (OMN-28882).

A node that needs a vector resolves the protocol from its container. The request
is sent by ``node_llm_embedding_effect``'s handler, never by the asking node.
That handler's transport requires ``LLM_ENDPOINT_CIDR_ALLOWLIST`` and
``LOCAL_LLM_SHARED_SECRET``; without them no request is sent.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from omnibase_infra.nodes.node_llm_embedding_effect import (
    HandlerEmbeddingOpenaiCompatible,
    ModelLlmEmbeddingRequest,
    ModelLlmEmbeddingResponse,
)

from omnimarket.protocols.protocol_embedding_effect import ProtocolEmbeddingEffect

if TYPE_CHECKING:
    from omnibase_core.models.runtime.model_domain_plugin import (
        ModelDomainPluginConfig,
        ModelDomainPluginResult,
    )

logger = logging.getLogger(__name__)

PLUGIN_ID = "embedding-request-effect"


class HandlerEmbeddingRequestEffect:
    """Send one embedding request through the embedding effect handler."""

    async def handle(
        self, request: ModelLlmEmbeddingRequest
    ) -> ModelLlmEmbeddingResponse:
        effect = HandlerEmbeddingOpenaiCompatible(target_name="omnimarket-embedding")
        try:
            return await effect.execute(request)
        finally:
            await effect.close()

    async def execute(
        self, request: ModelLlmEmbeddingRequest
    ) -> ModelLlmEmbeddingResponse:
        """``ProtocolEmbeddingEffect``."""
        return await self.handle(request)


class PluginEmbeddingRequestEffect:
    """Registers the handler above under ``ProtocolEmbeddingEffect``.

    A domain plugin, found through the ``onex.domain_plugins`` entry point.
    """

    @property
    def plugin_id(self) -> str:
        return PLUGIN_ID

    @property
    def display_name(self) -> str:
        return "Embedding effect provider"

    def should_activate(self, _config: ModelDomainPluginConfig) -> bool:
        return True

    async def initialize(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        from omnibase_core.models.runtime.model_domain_plugin import (
            ModelDomainPluginResult,
        )

        return ModelDomainPluginResult(
            plugin_id=self.plugin_id, success=True, message="nothing to initialize"
        )

    async def wire_handlers(
        self, config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        from omnibase_core.models.runtime.model_domain_plugin import (
            ModelDomainPluginResult,
        )

        if config.container.service_registry is None:
            logger.warning(
                "DEGRADED_MODE: ServiceRegistry unavailable, embedding effect not registered (correlation_id=%s)",
                config.correlation_id,
            )
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id, reason="ServiceRegistry not available"
            )
        provider = HandlerEmbeddingRequestEffect()
        try:
            await config.container.service_registry.register_instance(
                cast("type[Any]", ProtocolEmbeddingEffect),
                provider,
            )
        except Exception as exc:
            logger.exception(
                "Failed to register ProtocolEmbeddingEffect (correlation_id=%s)",
                config.correlation_id,
            )
            return ModelDomainPluginResult.failed(
                plugin_id=self.plugin_id, error_message=str(exc)
            )
        return ModelDomainPluginResult(
            plugin_id=self.plugin_id,
            success=True,
            message="ProtocolEmbeddingEffect provider registered",
            services_registered=[ProtocolEmbeddingEffect.__name__],
        )

    async def wire_dispatchers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        from omnibase_core.models.runtime.model_domain_plugin import (
            ModelDomainPluginResult,
        )

        return ModelDomainPluginResult.skipped(
            plugin_id=self.plugin_id, reason="provider-only plugin; no dispatch routes"
        )

    async def start_consumers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        from omnibase_core.models.runtime.model_domain_plugin import (
            ModelDomainPluginResult,
        )

        return ModelDomainPluginResult.skipped(
            plugin_id=self.plugin_id, reason="provider-only plugin; no subscriptions"
        )

    async def shutdown(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        from omnibase_core.models.runtime.model_domain_plugin import (
            ModelDomainPluginResult,
        )

        return ModelDomainPluginResult(
            plugin_id=self.plugin_id, success=True, message="nothing to close"
        )


__all__ = ["HandlerEmbeddingRequestEffect", "PluginEmbeddingRequestEffect"]
