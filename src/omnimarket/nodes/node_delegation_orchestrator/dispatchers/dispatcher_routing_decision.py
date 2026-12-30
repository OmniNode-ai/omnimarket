# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dispatcher adapter for routing decision events.

Routes ModelRoutingDecision payloads to HandlerDelegationWorkflow.handle_routing_decision(),
which transitions RECEIVED -> ROUTED and emits inference intents.

Related:
    - OMN-7040: Node-based delegation pipeline
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
from uuid import uuid4, uuid5

from omnibase_core.enums import EnumNodeKind
from omnibase_core.models.event_bus.model_event_headers import ModelEventHeaders
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus import ProtocolEventEnvelope
from omnibase_core.protocols.event_bus.protocol_event_bus_headers import (
    ProtocolEventBusHeaders,
)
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

from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.topic_utils import (
    derive_event_type_from_topic,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

if TYPE_CHECKING:
    from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus
    from omnibase_infra.models.dispatch.model_dispatch_context import (
        ModelDispatchContext,
    )

    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
        HandlerDelegationWorkflow,
    )
    from omnimarket.protocols.protocol_user_runtime_models import (
        ProtocolUserRuntimeModels,
    )

__all__ = ["DispatcherRoutingDecision"]

logger = logging.getLogger(__name__)

TOPIC_ID_ROUTING_DECISION = "delegation.routing-decision"


class DispatcherRoutingDecision(MixinAsyncCircuitBreaker):
    """Dispatcher for routing decision events from the routing reducer."""

    def __init__(
        self,
        handler: HandlerDelegationWorkflow,
        event_bus: ProtocolEventBus | None = None,
        user_runtimes: ProtocolUserRuntimeModels | None = None,
    ) -> None:
        self._handler = handler
        self._event_bus = event_bus
        # The tenant's own model list. Injected, never built here; absent means every request stays unaddressed.
        self._user_runtimes = user_runtimes
        self._init_circuit_breaker(
            threshold=3,
            reset_timeout=20.0,
            service_name="dispatcher.delegation.routing-decision",
            transport_type=EnumInfraTransportType.KAFKA,
        )

    @property
    def dispatcher_id(self) -> str:
        return "dispatcher.delegation.routing-decision"

    @property
    def category(self) -> EnumMessageCategory:
        return EnumMessageCategory.EVENT

    @property
    def message_types(self) -> set[str]:
        return {"ModelRoutingDecision", "omnibase-infra.routing-decision"}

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

    async def handle(
        self,
        envelope: ModelEventEnvelope[object] | dict[str, object],
    ) -> ModelDispatchResult:
        started_at = datetime.now(UTC)
        correlation_id, raw_payload = extract_envelope_fields(envelope)

        try:
            async with self._circuit_breaker_lock:
                await self._check_circuit_breaker("handle", correlation_id)

            payload = raw_payload
            if not isinstance(payload, ModelRoutingDecision):
                if isinstance(payload, dict):
                    payload = ModelRoutingDecision.model_validate(payload)
                else:
                    return ModelDispatchResult(
                        dispatch_id=uuid4(),
                        status=EnumDispatchStatus.INVALID_MESSAGE,
                        topic=TOPIC_ID_ROUTING_DECISION,
                        dispatcher_id=self.dispatcher_id,
                        started_at=started_at,
                        completed_at=started_at,
                        duration_ms=0.0,
                        error_message=f"Expected ModelRoutingDecision, got {type(payload).__name__}",
                        correlation_id=correlation_id,
                        output_events=[],
                    )

            assert isinstance(payload, ModelRoutingDecision)

            intents = self._handler.handle_routing_decision(payload)
            output_events: list[BaseModel] = list(intents)
            if self._event_bus is not None and output_events:
                # OMN-17228: the tenant DIMENSION rides this envelope too. Same
                # omission and same carry as the other three direct-publish
                # sites on this orchestrator -- the delegation's own recorded
                # tenant, never a default.
                tenant_id = self._handler.recorded_tenant_id(correlation_id)
                unpublished: list[BaseModel] = []
                for idx, event in enumerate(output_events):
                    topic = getattr(event, "topic", None)
                    if topic is None and isinstance(event, ModelInferenceIntent):
                        topic = TOPIC_ID_INFERENCE_REQUEST
                    if topic is None:
                        unpublished.append(event)
                        continue
                    output_envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
                        envelope_id=uuid5(
                            correlation_id,
                            f"{type(event).__name__}:{idx}",
                        ),
                        payload=event,
                        correlation_id=correlation_id,
                        event_type=derive_event_type_from_topic(topic),
                        envelope_timestamp=datetime.now(UTC),
                        tenant_id=tenant_id,
                    )
                    destination = None
                    if (
                        isinstance(event, ModelInferenceIntent)
                        and payload.route == OWN_MACHINE_ROUTE
                    ):
                        # OMN-28107: the routing decision already names the machine.
                        destination = payload.provider
                    elif (
                        self._user_runtimes is not None
                        and isinstance(event, ModelInferenceIntent)
                        and tenant_id is not None
                    ):
                        destination = await self._user_runtimes.runtime_for(
                            tenant_id, payload.selected_model
                        )
                    if destination is None:
                        await self._event_bus.publish_envelope(
                            envelope=cast(
                                ProtocolEventEnvelope[object],
                                output_envelope,
                            ),
                            topic=topic,
                        )
                    else:
                        # A model on the user's own runtime: the same envelope, addressed to that runtime.
                        await self._event_bus.publish(
                            topic,
                            None,
                            json.dumps(output_envelope.model_dump(mode="json")).encode(
                                "utf-8"
                            ),
                            cast(
                                ProtocolEventBusHeaders,
                                ModelEventHeaders(
                                    source="delegation-routing",
                                    event_type=topic,
                                    content_type="application/json",
                                    timestamp=datetime.now(UTC),
                                    correlation_id=correlation_id,
                                    destination=destination,
                                ),
                            ),
                        )
                    logger.info(
                        "DispatcherRoutingDecision published %s to %s",
                        type(event).__name__,
                        topic,
                        extra={"correlation_id": str(correlation_id)},
                    )
                output_events = list(unpublished)

            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000

            async with self._circuit_breaker_lock:
                await self._reset_circuit_breaker()

            logger.info(
                "DispatcherRoutingDecision processed decision",
                extra={
                    "correlation_id": str(correlation_id),
                    "selected_model": payload.selected_model,
                    "intent_count": len(intents),
                    "duration_ms": duration_ms,
                },
            )

            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.SUCCESS,
                topic=TOPIC_ID_ROUTING_DECISION,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                correlation_id=correlation_id,
                output_events=output_events,
            )

        except InfraUnavailableError as e:
            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000
            logger.error(
                "DispatcherRoutingDecision circuit open: %s",
                sanitize_error_message(e),
                extra={"correlation_id": str(correlation_id)},
            )
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.HANDLER_ERROR,
                topic=TOPIC_ID_ROUTING_DECISION,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                error_message=sanitize_error_message(e),
                correlation_id=correlation_id,
                output_events=[],
            )

        except (ValidationError, ValueError, KeyError) as e:
            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.INVALID_MESSAGE,
                topic=TOPIC_ID_ROUTING_DECISION,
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
                "DispatcherRoutingDecision failed: %s",
                sanitize_error_message(e),
                extra={"correlation_id": str(correlation_id)},
            )
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.HANDLER_ERROR,
                topic=TOPIC_ID_ROUTING_DECISION,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                error_message=sanitize_error_message(e),
                correlation_id=correlation_id,
                output_events=[],
            )
