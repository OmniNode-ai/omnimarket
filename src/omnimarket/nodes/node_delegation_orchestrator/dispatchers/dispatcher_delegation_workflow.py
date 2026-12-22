# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Canonical dispatcher for the delegation workflow handler."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
from uuid import UUID, uuid4, uuid5

from omnibase_core.enums import EnumNodeKind
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.enums import (
    EnumDispatchStatus,
    EnumInfraTransportType,
    EnumMessageCategory,
)
from omnibase_infra.errors import InfraUnavailableError
from omnibase_infra.mixins import MixinAsyncCircuitBreaker
from omnibase_infra.models.dispatch.model_dispatch_result import ModelDispatchResult
from omnibase_infra.nodes.node_registration_orchestrator.dispatchers._util_envelope_extract import (
    extract_envelope_fields,
)
from omnibase_infra.utils import sanitize_error_message
from pydantic import BaseModel, ValidationError

from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_DELEGATION_COMPLETED,
    TOPIC_ID_DELEGATION_COMPLETED_V2,
    TOPIC_ID_DELEGATION_FAILED,
    TOPIC_ID_DELEGATION_FAILED_ROUTED_V2,
    TOPIC_ID_DELEGATION_FAILED_UNROUTED_V2,
    TOPIC_ID_INFERENCE_REQUEST,
    TOPIC_ID_QUALITY_GATE_REQUEST,
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.topic_utils import (
    derive_event_type_from_topic,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationCompleted,
    ModelDelegationFailed,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_terminal_v2 import (
    ModelDelegationTerminalCompletedV2,
    ModelDelegationTerminalFailedRoutedV2,
    ModelDelegationTerminalFailedUnroutedV2,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_quality_gate_intent import (
    ModelQualityGateIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.run_steps import (
    publish_run_steps,
    run_steps_for_terminal,
)

if TYPE_CHECKING:
    from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus
    from omnibase_infra.models.dispatch.model_dispatch_context import (
        ModelDispatchContext,
    )

    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
        DelegationWorkflowInput,
        HandlerDelegationWorkflow,
    )

__all__ = ["DispatcherDelegationWorkflow"]

logger = logging.getLogger(__name__)

TOPIC_ID_DELEGATION_WORKFLOW = "delegation.workflow"
_INTENT_TOPICS = {
    ModelRoutingIntent: TOPIC_ID_ROUTING_REQUEST,
    ModelInferenceIntent: TOPIC_ID_INFERENCE_REQUEST,
    ModelQualityGateIntent: TOPIC_ID_QUALITY_GATE_REQUEST,
    # OMN-14600: the terminal is a bare class emit (no .topic field) --
    # class-keyed, same as every other intent this dispatcher resolves.
    ModelDelegationCompleted: TOPIC_ID_DELEGATION_COMPLETED,
    ModelDelegationFailed: TOPIC_ID_DELEGATION_FAILED,
    # OMN-17802: the v2 terminal family is resolved by class exactly as the v1
    # pair above is. Each concrete class has its OWN topic, which is what keeps
    # this map injective -- two failure classes sharing one topic is refused at
    # boot by assert_published_events_injective.
    ModelDelegationTerminalCompletedV2: TOPIC_ID_DELEGATION_COMPLETED_V2,
    ModelDelegationTerminalFailedRoutedV2: TOPIC_ID_DELEGATION_FAILED_ROUTED_V2,
    ModelDelegationTerminalFailedUnroutedV2: TOPIC_ID_DELEGATION_FAILED_UNROUTED_V2,
}


def _consumed_envelope_tenant_id(envelope: object) -> str | None:
    """Return the tenant the CONSUMED envelope recorded, or ``None``.

    OMN-18565. Accepts both shapes this dispatcher is handed -- a typed
    :class:`ModelEventEnvelope` and the raw ``dict`` the bus hands over on the
    untyped path -- because the tenant must not depend on which of the two
    arrived. Reports only what a producer wrote: a blank, non-string or absent
    value reads as absent rather than becoming an identity downstream.
    """
    if isinstance(envelope, ModelEventEnvelope):
        tenant_id: object = envelope.tenant_id
    elif isinstance(envelope, dict):
        tenant_id = envelope.get("tenant_id")
    else:
        return None
    if isinstance(tenant_id, str) and tenant_id.strip():
        return tenant_id.strip()
    return None


class DispatcherDelegationWorkflow(MixinAsyncCircuitBreaker):
    """Dispatcher that delegates payload authority to HandlerDelegationWorkflow."""

    def __init__(
        self,
        handler: HandlerDelegationWorkflow,
        event_bus: ProtocolEventBus | None = None,
    ) -> None:
        self._handler = handler
        self._event_bus = event_bus
        self._init_circuit_breaker(
            threshold=3,
            reset_timeout=20.0,
            service_name="dispatcher.delegation.workflow",
            transport_type=EnumInfraTransportType.KAFKA,
        )

    @property
    def dispatcher_id(self) -> str:
        return "dispatcher.delegation.workflow"

    @property
    def category(self) -> EnumMessageCategory:
        return EnumMessageCategory.EVENT

    @property
    def message_types(self) -> set[str]:
        return {
            "ModelAgentTaskLifecycleEvent",
            "ModelDelegationRequest",
            "ModelInferenceResponseData",
            "ModelInvocationCommand",
            "ModelQualityGateResult",
            "ModelRoutingDecision",
            "omnibase-infra.agent-task-lifecycle",
            "omnibase-infra.delegation-request",
            "omnibase-infra.inference-response",
            "omnibase-infra.invocation",
            "omnibase-infra.quality-gate-result",
            "omnibase-infra.routing-decision",
        }

    @property
    def node_kind(self) -> EnumNodeKind:
        return EnumNodeKind.ORCHESTRATOR

    async def handle_with_context(
        self,
        envelope: ModelEventEnvelope[object],
        context: ModelDispatchContext,
    ) -> ModelDispatchResult:
        _ = context
        return await self.handle(envelope)

    async def _publish_events_direct(
        self,
        events: list[BaseModel],
        correlation_id: UUID,
        consumed_tenant_id: str | None = None,
    ) -> list[BaseModel]:
        """Publish topic-bearing events directly when the bus is wired."""
        # OMN-17228: the tenant DIMENSION rides every envelope this site
        # publishes. The event envelope `tenant_id` is the attribution a
        # projection writer reads for a payload model that carries no tenant
        # field of its own, and `ModelQualityGateResult` is exactly that model,
        # so the quality-gate-request intent published below decides whether the
        # verdict coming back from the reducer is attributable at all: the
        # runtime's dispatch-result applier copies `consumed_envelope.tenant_id`
        # onto what a node returns (OMN-16831), and it faithfully copied `None`.
        #
        # Resolved ONCE per dispatch rather than per event: every event in this
        # batch belongs to the one delegation `correlation_id` names.
        #
        # OMN-18565: the CONSUMED envelope is consulted first, and the FSM
        # record is the fallback. `recorded_tenant_id` reads
        # `HandlerDelegationWorkflow._workflows` keyed by correlation id and
        # returns None for a correlation THIS PROCESS does not hold -- which is
        # every correlation, on any replica that did not itself handle the
        # opening delegation-request. The stamp then silently reverted to None
        # and the verdict coming back from the quality-gate reducer was
        # unattributable again, which is the state OMN-17228's fix was measured
        # not to have reached on staging.
        #
        # The consumed envelope is the same identity by construction and needs
        # no process-local state to read: the runtime's dispatch-result applier
        # copies `consumed_envelope.tenant_id` onto whatever a node returns, so
        # the event that triggered this dispatch already carries the tenant the
        # gateway verified upstream. Still CARRIED, NEVER SOURCED -- nothing
        # here invents an identity, and both authorities keep None as None.
        tenant_id = consumed_tenant_id or self._handler.recorded_tenant_id(
            correlation_id
        )
        # OMN-27474 AC28: a terminal in this batch also carries its run's steps.
        steps = run_steps_for_terminal(
            events,
            handler=self._handler,
            correlation_id=correlation_id,
            tenant_id=tenant_id,
        )
        if self._event_bus is None:
            return [*events, *steps]

        unpublished: list[BaseModel] = []
        for idx, event in enumerate(events):
            topic = getattr(event, "topic", None)
            if topic is None:
                topic = _INTENT_TOPICS.get(type(event))
            if topic is None:
                unpublished.append(event)
                continue
            envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
                envelope_id=uuid5(correlation_id, f"{type(event).__name__}:{idx}"),
                payload=event,
                correlation_id=correlation_id,
                event_type=derive_event_type_from_topic(topic),
                envelope_timestamp=datetime.now(UTC),
                tenant_id=tenant_id,
            )
            await self._event_bus.publish_envelope(
                envelope=envelope,  # type: ignore[arg-type]
                topic=topic,
            )
            logger.info(
                "DispatcherDelegationWorkflow published %s to %s (correlation_id=%s)",
                type(event).__name__,
                topic,
                str(correlation_id),
            )
        await publish_run_steps(
            self._event_bus,
            steps,
            correlation_id=correlation_id,
            tenant_id=tenant_id,
        )
        return unpublished

    async def handle(self, envelope: object) -> ModelDispatchResult:
        started_at = datetime.now(UTC)
        correlation_id = uuid4()

        try:
            if not isinstance(envelope, (dict, ModelEventEnvelope)):
                return ModelDispatchResult(
                    dispatch_id=uuid4(),
                    status=EnumDispatchStatus.INVALID_MESSAGE,
                    topic=TOPIC_ID_DELEGATION_WORKFLOW,
                    dispatcher_id=self.dispatcher_id,
                    started_at=started_at,
                    completed_at=started_at,
                    duration_ms=0.0,
                    error_message=f"Unsupported envelope type: {type(envelope).__name__}",
                    correlation_id=correlation_id,
                    output_events=[],
                )

            extracted_correlation_id, raw_payload = extract_envelope_fields(
                cast("ModelEventEnvelope[object] | dict[str, object]", envelope)
            )
            correlation_id = extracted_correlation_id or correlation_id

            async with self._circuit_breaker_lock:
                await self._check_circuit_breaker("handle", correlation_id)

            events = await self._handler.handle(
                cast("DelegationWorkflowInput", raw_payload)
            )
            unpublished = await self._publish_events_direct(
                events,
                correlation_id,
                _consumed_envelope_tenant_id(envelope),
            )

            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000

            async with self._circuit_breaker_lock:
                await self._reset_circuit_breaker()

            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.SUCCESS,
                topic=TOPIC_ID_DELEGATION_WORKFLOW,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                correlation_id=correlation_id,
                output_events=unpublished,
            )

        except InfraUnavailableError as e:
            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000
            async with self._circuit_breaker_lock:
                await self._record_circuit_failure("handle")
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.HANDLER_ERROR,
                topic=TOPIC_ID_DELEGATION_WORKFLOW,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                error_message=sanitize_error_message(e),
                correlation_id=correlation_id,
                output_events=[],
            )
        except (ValidationError, ValueError, KeyError, TypeError, AttributeError) as e:
            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.INVALID_MESSAGE,
                topic=TOPIC_ID_DELEGATION_WORKFLOW,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                error_message=sanitize_error_message(e),
                correlation_id=correlation_id,
                output_events=[],
            )
        except Exception as e:
            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000
            async with self._circuit_breaker_lock:
                await self._record_circuit_failure("handle")
            logger.error(
                "DispatcherDelegationWorkflow failed: %s",
                sanitize_error_message(e),
                extra={"correlation_id": str(correlation_id)},
            )
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.HANDLER_ERROR,
                topic=TOPIC_ID_DELEGATION_WORKFLOW,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                error_message=sanitize_error_message(e),
                correlation_id=correlation_id,
                output_events=[],
            )
