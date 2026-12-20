# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dispatcher adapter for quality gate result events.

Routes ModelQualityGateResult payloads to HandlerDelegationWorkflow.handle_gate_result(),
which transitions INFERENCE_COMPLETED -> GATE_EVALUATED and emits completion/failure events.

Related:
    - OMN-7040: Node-based delegation pipeline
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING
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

from omnimarket.models.delegation.wire.model_quality_gate_record import (
    ModelQualityGateRecord,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_DELEGATION_COMPLETED,
    TOPIC_ID_DELEGATION_COMPLETED_V2,
    TOPIC_ID_DELEGATION_FAILED,
    TOPIC_ID_DELEGATION_FAILED_ROUTED_V2,
    TOPIC_ID_DELEGATION_FAILED_UNROUTED_V2,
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
from omnimarket.nodes.node_delegation_orchestrator.run_steps import (
    publish_run_steps,
    run_steps_for_terminal,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)

if TYPE_CHECKING:
    from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus

    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
        HandlerDelegationWorkflow,
    )

__all__ = ["DispatcherQualityGateResult"]

logger = logging.getLogger(__name__)

TOPIC_ID_QUALITY_GATE_RESULT = "delegation.quality-gate-result"
# OMN-14600: the terminal is now a bare class emit (ModelDelegationCompleted /
# ModelDelegationFailed, no .topic field) -- resolve it the same way
# DispatcherDelegationWorkflow's _INTENT_TOPICS resolves its own class-keyed
# emits, since this dispatcher publishes the terminal directly rather than
# handing it to the external applier.
_TERMINAL_TOPICS: dict[type, str] = {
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


class DispatcherQualityGateResult(MixinAsyncCircuitBreaker):
    """Dispatcher for quality gate result events."""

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
            service_name="dispatcher.delegation.quality-gate-result",
            transport_type=EnumInfraTransportType.KAFKA,
        )

    async def _publish_events_direct(
        self,
        events: list[BaseModel],
        correlation_id: UUID,
    ) -> list[BaseModel]:
        """Publish events with a .topic attribute directly to the event bus.

        Returns the subset of events NOT published (to pass to output_events for
        the DispatchResultApplier when no direct bus is available). When the bus
        is wired, all routable events are published here and output_events is
        returned empty to prevent double-publish.
        """

        # OMN-17228: same envelope-construction site, same omission, same carry
        # as DispatcherDelegationWorkflow. The terminals published here do name
        # their tenant in their own payload, so this is not the hop that failed
        # the business proof -- but leaving one of the two direct-publish sites
        # unstamped would make the attribution depend on which hop a consumer
        # happens to read from, which is how this seam drifted in the first
        # place.
        tenant_id = self._handler.recorded_tenant_id(correlation_id)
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
                topic = _TERMINAL_TOPICS.get(type(event))
            if topic is None:
                unpublished.append(event)
                continue
            envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
                envelope_id=uuid5(correlation_id, f"{type(event).__name__}:{idx}"),
                payload=event,
                correlation_id=correlation_id,
                envelope_timestamp=datetime.now(UTC),
                tenant_id=tenant_id,
            )
            await self._event_bus.publish_envelope(
                envelope,  # type: ignore[arg-type]
                topic=topic,
            )
            logger.debug(
                "DispatcherQualityGateResult published %s to %s (correlation_id=%s)",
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

    @property
    def dispatcher_id(self) -> str:
        return "dispatcher.delegation.quality-gate-result"

    @property
    def category(self) -> EnumMessageCategory:
        return EnumMessageCategory.EVENT

    @property
    def message_types(self) -> set[str]:
        return {"ModelQualityGateResult", "omnibase-infra.quality-gate-result"}

    @property
    def node_kind(self) -> EnumNodeKind:
        return EnumNodeKind.ORCHESTRATOR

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
            if isinstance(payload, dict) and "record_key" in payload:
                # The in-process port publishes its own decision record to this
                # topic. It describes a decision already made on a run this
                # workflow does not hold, so it is read and acknowledged, never
                # fed to the workflow.
                ModelQualityGateRecord.model_validate(payload)
                completed_at = datetime.now(UTC)
                return ModelDispatchResult(
                    dispatch_id=uuid4(),
                    status=EnumDispatchStatus.SUCCESS,
                    topic=TOPIC_ID_QUALITY_GATE_RESULT,
                    dispatcher_id=self.dispatcher_id,
                    started_at=started_at,
                    completed_at=completed_at,
                    duration_ms=(completed_at - started_at).total_seconds() * 1000,
                    correlation_id=correlation_id,
                    output_events=[],
                )
            if not isinstance(payload, ModelQualityGateResult):
                if isinstance(payload, dict):
                    payload = ModelQualityGateResult.model_validate(payload)
                else:
                    return ModelDispatchResult(
                        dispatch_id=uuid4(),
                        status=EnumDispatchStatus.INVALID_MESSAGE,
                        topic=TOPIC_ID_QUALITY_GATE_RESULT,
                        dispatcher_id=self.dispatcher_id,
                        started_at=started_at,
                        completed_at=started_at,
                        duration_ms=0.0,
                        error_message=f"Expected ModelQualityGateResult, got {type(payload).__name__}",
                        correlation_id=correlation_id,
                        output_events=[],
                    )

            assert isinstance(payload, ModelQualityGateResult)

            events = self._handler.handle_gate_result(payload)
            unpublished = await self._publish_events_direct(
                list(events), correlation_id
            )

            completed_at = datetime.now(UTC)
            duration_ms = (completed_at - started_at).total_seconds() * 1000

            async with self._circuit_breaker_lock:
                await self._reset_circuit_breaker()

            logger.info(
                "DispatcherQualityGateResult processed gate result",
                extra={
                    "correlation_id": str(correlation_id),
                    "passed": payload.passed,
                    "event_count": len(events),
                    "duration_ms": duration_ms,
                },
            )

            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.SUCCESS,
                topic=TOPIC_ID_QUALITY_GATE_RESULT,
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
            logger.error(
                "DispatcherQualityGateResult circuit open: %s",
                sanitize_error_message(e),
                extra={"correlation_id": str(correlation_id)},
            )
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.HANDLER_ERROR,
                topic=TOPIC_ID_QUALITY_GATE_RESULT,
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
                topic=TOPIC_ID_QUALITY_GATE_RESULT,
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
                "DispatcherQualityGateResult failed: %s",
                sanitize_error_message(e),
                extra={"correlation_id": str(correlation_id)},
            )
            return ModelDispatchResult(
                dispatch_id=uuid4(),
                status=EnumDispatchStatus.HANDLER_ERROR,
                topic=TOPIC_ID_QUALITY_GATE_RESULT,
                dispatcher_id=self.dispatcher_id,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                error_message=sanitize_error_message(e),
                correlation_id=correlation_id,
                output_events=[],
            )
