# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_projection_request_noop_compute."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from omnimarket.enums.enum_projection_noop_reason import EnumProjectionNoopReason
from omnimarket.models.model_projection_request_noop import (
    ModelProjectionRequestNoopComputeRequest,
    ModelProjectionRequestNoopComputeResult,
    ModelRequestNoopFacts,
    ModelRequestNoopFields,
)
from omnimarket.protocols.protocol_projection_request_noop import (
    ProtocolProjectionRequestNoop,
)

if TYPE_CHECKING:
    from omnibase_core.models.runtime.model_domain_plugin import (
        ModelDomainPluginConfig,
        ModelDomainPluginResult,
    )

logger = logging.getLogger(__name__)

PLUGIN_ID = "projection_request_noop"
# The registry's key: typed as a plain class, since a protocol is abstract.
_DECISION: type = ProtocolProjectionRequestNoop


class HandlerProjectionRequestNoopCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelProjectionRequestNoopComputeRequest,
    ) -> ModelProjectionRequestNoopComputeResult:
        request_noop_value = request_noop(
            facts=request.facts,
        )
        return ModelProjectionRequestNoopComputeResult(
            request_noop=request_noop_value,
        )


def request_noop(
    facts: ModelRequestNoopFacts,
) -> ModelRequestNoopFields:
    """Say what a delivery that wrote no row publishes about it.

    The facts of one delivery: is_request, the delivery is the delegation
    request command; projected, something was written; has_tenant, a tenant
    is known for it; has_run_id, it names the run (the non-blank
    correlation_id the prompt is held under); has_prompt, it carries a
    non-blank prompt; held, its prompt is kept in the hold.

    Answer a record whose reason is EnumProjectionNoopReason.SKIPPED only
    when is_request is true, projected is false, has_tenant is true,
    has_run_id is true, has_prompt is true and held is true. Every other
    combination of the six facts answers a record whose reason is None.
    """
    if (
        facts.is_request
        and not facts.projected
        and facts.has_tenant
        and facts.has_run_id
        and facts.has_prompt
        and facts.held
    ):
        return ModelRequestNoopFields(reason=EnumProjectionNoopReason.SKIPPED)
    return ModelRequestNoopFields(reason=None)


class PluginProjectionRequestNoop:
    """Registers the handler above under ``ProtocolProjectionRequestNoop``.

    A domain plugin, found through the ``onex.domain_plugins`` entry point.
    """

    @property
    def plugin_id(self) -> str:
        return PLUGIN_ID

    @property
    def display_name(self) -> str:
        return "Projection Request No-op"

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
                "DEGRADED_MODE: ServiceRegistry unavailable, no-op decision not registered (correlation_id=%s)",
                config.correlation_id,
            )
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id, reason="ServiceRegistry not available"
            )
        decision = HandlerProjectionRequestNoopCompute()
        try:
            await config.container.service_registry.register_instance(
                _DECISION, decision
            )
        except Exception as exc:
            logger.exception(
                "Failed to register ProtocolProjectionRequestNoop (correlation_id=%s)",
                config.correlation_id,
            )
            return ModelDomainPluginResult.failed(
                plugin_id=self.plugin_id, error_message=str(exc)
            )
        logger.info(
            "Registered %s as ProtocolProjectionRequestNoop (correlation_id=%s)",
            HandlerProjectionRequestNoopCompute.__name__,
            config.correlation_id,
        )
        return ModelDomainPluginResult(
            plugin_id=self.plugin_id,
            success=True,
            message="ProtocolProjectionRequestNoop provider registered",
            services_registered=[ProtocolProjectionRequestNoop.__name__],
        )

    async def wire_dispatchers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        from omnibase_core.models.runtime.model_domain_plugin import (
            ModelDomainPluginResult,
        )

        return ModelDomainPluginResult.skipped(
            plugin_id=self.plugin_id,
            reason="provider-only plugin; dispatch routes are contract-managed",
        )

    async def start_consumers(
        self, _config: ModelDomainPluginConfig
    ) -> ModelDomainPluginResult:
        from omnibase_core.models.runtime.model_domain_plugin import (
            ModelDomainPluginResult,
        )

        return ModelDomainPluginResult.skipped(
            plugin_id=self.plugin_id,
            reason="provider-only plugin; no topic subscriptions",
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
