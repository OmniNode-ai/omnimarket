# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Learn the routed model of a bus run before its terminal arrives (OMN-18925).

On the bus path the routing decision is made by the delegation chain, so a port
that waits only for the completed or failed result knows no model when neither
arrives. This reads the run's own routing decision into the dispatch progress,
which every ending without a terminal is built from. The read joins no consumer
group, so it adds no group join to a run.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from uuid import UUID

from omnibase_core.protocols.runtime.protocol_local_runtime_bus import (
    ProtocolLocalRuntimeUngroupedBus,
)
from pydantic import ValidationError

from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.dispatch_progress import (
    budget_cancelled_result,
    dispatch_stage,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_dispatch_progress import (
    ModelDelegationDispatchProgress,
)

logger = logging.getLogger(__name__)


def _decision_of(message: object) -> ModelRoutingDecision | None:
    value = getattr(message, "value", None)
    if not isinstance(value, bytes | bytearray | str):
        return None
    try:
        raw = json.loads(value)
        if not isinstance(raw, dict):
            return None
        return ModelRoutingDecision.model_validate(raw.get("payload", raw))
    except (ValueError, ValidationError):
        return None


@asynccontextmanager
async def routed_model_read(
    event_bus: object,
    *,
    topic: str | None,
    correlation_id: UUID,
    progress: ModelDelegationDispatchProgress,
) -> AsyncIterator[None]:
    """Record this run's routed rung in ``progress`` while the body runs.

    Open it before the request is published: the read starts at the log end.
    The last decision wins, so an escalated run names the rung it was on. A bus
    with no group-less read is not read, and a failed read never fails the run.
    ``topic`` is the contract's routing-decision topic; None reads nothing.
    """
    if topic is None or not isinstance(event_bus, ProtocolLocalRuntimeUngroupedBus):
        yield
        return

    async def on_message(message: object) -> None:
        decision = _decision_of(message)
        if decision is None or decision.correlation_id != correlation_id:
            return
        backend_ref = decision.selected_backend_ref or None
        progress.in_flight_attempt = {
            "tier": decision.tier_name or decision.cost_tier,
            "backend_id": backend_ref or str(decision.selected_backend_id),
            "model_id": decision.selected_model,
            "provider_id": decision.provider,
        }
        # A provider identity, never the endpoint address (OMN-17013).
        progress.in_flight_endpoint_ref = backend_ref or decision.provider

    stop: Callable[[], Awaitable[None]] | None = None
    try:
        with dispatch_stage("subscribe"):
            stop = await event_bus.subscribe_ungrouped(topic, on_message)
    except Exception:
        logger.warning(
            "routing decision of correlation_id=%s is not read; an ending with "
            "no terminal will name no model",
            correlation_id,
            exc_info=True,
        )
    try:
        yield
    finally:
        if stop is not None:
            try:
                with dispatch_stage("terminal_cleanup"):
                    await stop()
            except Exception:
                logger.warning(
                    "routing decision read of correlation_id=%s did not stop",
                    correlation_id,
                    exc_info=True,
                )


def with_routed_model(
    result: Mapping[str, object], progress: ModelDelegationDispatchProgress
) -> dict[str, object]:
    """``result`` naming the routed model, when it timed out after routing."""
    if (
        progress.in_flight_attempt is None
        or result.get("status") != "timeout"
        or result.get("model_name")
        or result.get("model_used")
    ):
        return dict(result)
    routed = budget_cancelled_result(
        progress,
        cancel_message=str(result.get("error_message") or "delegation timed out"),
        cancelled_stage="terminal_wait",
    )
    return {**result, **routed}


__all__ = ["routed_model_read", "with_routed_model"]
