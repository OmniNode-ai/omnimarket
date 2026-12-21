# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerRoutingIntent — executes ModelRoutingIntent from the delegation orchestrator.

Subscribes to onex.cmd.omnibase-infra.delegation-routing-request.v1.
Receives ModelRoutingIntent (the delegation request plus an optional
min_tier_name escalation hint), runs the deterministic routing reducer
delta(), and publishes ModelRoutingDecision to
onex.evt.omnibase-infra.routing-decision.v1 so the orchestrator's
DispatcherRoutingDecision can consume it.

This handler is the Kafka-native routing-intent consumer for the delegation
chain — the orchestrator publishes the intent, this node consumes it (OMN-12294).
"""

from __future__ import annotations

from pathlib import Path

from omnibase_core.models.delegation.wire import ModelRoutingIntent

from omnimarket.nodes.contract_topics import contract_publish_topics
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegation_routing_reducer.routing_intent_decider import (
    RoutingIntentDecider,
)

_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"

# Topic is sourced from the node contract at import time — never hardcoded inline.
_ROUTING_DECISION_TOPIC_SUFFIX = (
    "routing-decision.v1"  # onex-topic-allow: suffix used only for contract lookup
)


def _get_routing_decision_topic() -> str:
    """Return the full routing-decision publish topic from the contract.

    Fails fast at import time if the contract no longer declares the topic,
    preventing silent mis-wiring.
    """
    declared = contract_publish_topics(_CONTRACT_PATH)
    for topic in declared:
        if topic.endswith(_ROUTING_DECISION_TOPIC_SUFFIX):
            return topic
    raise RuntimeError(
        f"Contract {_CONTRACT_PATH} does not declare a publish topic ending with "
        f"{_ROUTING_DECISION_TOPIC_SUFFIX!r}. "
        "Update the contract before using HandlerRoutingIntent."
    )


TOPIC_ROUTING_DECISION: str = _get_routing_decision_topic()


class HandlerRoutingIntent(RoutingIntentDecider):
    """Execute ModelRoutingIntent and return ModelRoutingDecision.

    Unwraps the orchestrator's routing intent and runs the pure routing reducer
    delta() with the delegation request and optional escalation tier floor. The
    returned ModelRoutingDecision is published to TOPIC_ROUTING_DECISION by the
    runtime dispatch-result applier (the contract's publish_topics drives the
    auto-publish) — the handler does not publish directly.

    ``handle`` is the runtime dispatch entrypoint (handler_wiring resolves
    handle/handle_async, never __call__).
    """

    def handle(self, intent: ModelRoutingIntent) -> ModelRoutingDecision:
        """The decision for a caller that holds no tenant machine list."""
        return self.decide(intent, tenant_served_models=())


__all__ = ["HandlerRoutingIntent"]
