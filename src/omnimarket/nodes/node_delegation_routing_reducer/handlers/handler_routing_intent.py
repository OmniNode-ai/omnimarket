# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerRoutingIntent: the routing handler the runtime builds from the reducer's contract (OMN-28105).

It reads the models the tenant's own connected machines serve from the gateway session events on the bus, through the
bus record reader the container holds, and gives them to the routing decision. A tenant with no connected machine, and a
runtime with no reader, get the decision they had before.
"""

from __future__ import annotations

import asyncio

from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.delegation.wire import ModelRoutingIntent

from omnimarket.handlers.tenant_runtime_models import (
    container_tenant_runtime_models,
)
from omnimarket.models.model_tenant_machine_model import ModelTenantMachineModel
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegation_routing_reducer.routing_intent_decider import (
    RoutingIntentDecider,
)
from omnimarket.protocols.protocol_user_runtime_models import (
    ProtocolTenantServedModels,
)


class HandlerRoutingIntent(RoutingIntentDecider):
    """Reads the tenant's served models, then runs the routing decision with them."""

    def __init__(self, container: ModelONEXContainer) -> None:
        # Required, so the runtime injects its own container; an optional parameter would be left out.
        super().__init__()
        self._container = container
        self._served: ProtocolTenantServedModels | None = None

    async def handle(self, intent: ModelRoutingIntent) -> ModelRoutingDecision:
        """The routing decision for one request.

        A session topic that cannot be read raises: the tenant may hold a machine, and deciding without knowing would
        send its request to a provider silently.
        """
        machine = await self._tenant_machine(intent.payload.tenant_id)
        # The decision reads its overlay, quota and secret stores with blocking clients.
        return await asyncio.to_thread(self.decide, intent, tenant_machine=machine)

    async def _tenant_machine(
        self, tenant_id: str | None
    ) -> ModelTenantMachineModel | None:
        if not tenant_id:
            return None
        if self._served is None:
            self._served = await container_tenant_runtime_models(self._container)
        return (
            None
            if self._served is None
            else await self._served.machine_model(tenant_id)
        )


__all__ = ["HandlerRoutingIntent"]
