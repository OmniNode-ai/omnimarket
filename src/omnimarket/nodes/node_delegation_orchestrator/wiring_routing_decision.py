# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Registers the routing-decision dispatcher the engine runs, handed the tenant's own model list."""

from __future__ import annotations

from typing import TYPE_CHECKING

from omnibase_core.enums import EnumMessageCategory
from omnibase_core.models.dispatch.model_dispatch_route import ModelDispatchRoute

from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_routing_decision import (
    DispatcherRoutingDecision,
)

if TYPE_CHECKING:
    from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus
    from omnibase_infra.runtime import MessageDispatchEngine

    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
        HandlerDelegationWorkflow,
    )
    from omnimarket.protocols.protocol_user_runtime_models import (
        ProtocolUserRuntimeModels,
    )

ROUTE_ID_ROUTING_DECISION = "route.delegation.routing-decision"


def register_routing_decision_dispatcher(
    engine: MessageDispatchEngine,
    handler: HandlerDelegationWorkflow,
    event_bus: ProtocolEventBus | None,
    user_runtimes: ProtocolUserRuntimeModels | None,
) -> tuple[str, str]:
    """Register the one dispatcher that takes routing decisions, and its route. Returns (dispatcher_id, route_id)."""
    dispatcher = DispatcherRoutingDecision(
        handler, event_bus=event_bus, user_runtimes=user_runtimes
    )

    engine.register_dispatcher(
        dispatcher_id=dispatcher.dispatcher_id,
        dispatcher=dispatcher.handle_with_context,
        category=EnumMessageCategory.EVENT,
        message_types=dispatcher.message_types,
        node_kind=dispatcher.node_kind,
    )
    route = ModelDispatchRoute(
        route_id=ROUTE_ID_ROUTING_DECISION,
        topic_pattern="*.evt.*.routing-decision.*",
        message_category=EnumMessageCategory.EVENT,
        handler_id=dispatcher.dispatcher_id,
        message_type="omnibase-infra.routing-decision",
    )
    engine.register_route(route)
    return dispatcher.dispatcher_id, route.route_id


__all__ = ["ROUTE_ID_ROUTING_DECISION", "register_routing_decision_dispatcher"]
