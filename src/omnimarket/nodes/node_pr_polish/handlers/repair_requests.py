# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Send PR polish's repair requests to the delegation coordinator and wait for its answers.

The request and reply topics are the ``request_response`` instance of this node's contract,
carried in the request; the infra runtime owns publishing, correlation matching and the
bounded wait. A request that is refused or gets no completed answer is a failure with its
reason (OMN-28278). The bus is the caller's: it is started and closed here, never built here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from uuid import UUID

from omnibase_core.models.delegation.wire import ModelDelegationRequest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.nodes.node_pr_polish.models.model_repair_request import (
    ModelRepairRequestBatch,
    ModelRepairRequestOutcome,
)

if TYPE_CHECKING:
    from omnibase_core.protocols.event_bus.protocol_event_bus_publisher import (
        ProtocolEventBusPublisher,
    )
    from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka

_APP_NAME = "pr-polish"


async def handle_repair_requests(
    request: ModelRepairRequestBatch, bus: EventBusKafka
) -> ModelRepairRequestOutcome:
    """One request and one bounded wait per repair payload."""
    from omnibase_infra.errors import InfraTimeoutError
    from omnibase_infra.runtime.request_response_wiring import RequestResponseWiring

    instance = request.config.instances[0]
    sent = 0
    failures: list[str] = []
    try:
        await bus.start()
        try:
            wiring = RequestResponseWiring(
                cast("ProtocolEventBusPublisher", bus),
                environment=request.environment,
                app_name=_APP_NAME,
            )
            try:
                await wiring.wire_request_response(request.config)
                for item in request.payloads:
                    # The worker node names the lane's tenant; a payload without one is not sent.
                    command = ModelDelegationRequest.model_validate(
                        {**item.payload, "tenant_id": item.payload["tenant_id"]}
                    )
                    envelope = ModelEventEnvelope[ModelDelegationRequest](
                        payload=command,
                        correlation_id=command.correlation_id,
                        event_type=instance.request_topic,
                        envelope_timestamp=command.emitted_at,
                    )
                    try:
                        response = await wiring.send_request(
                            instance.name,
                            envelope.model_dump(mode="json"),
                            timeout_seconds=request.wait_seconds,
                        )
                    except (InfraTimeoutError, RuntimeError) as exc:
                        # The request left: it was refused, or nothing answered.
                        sent += 1
                        failures.append(str(exc))
                        continue
                    sent += 1
                    failures.extend(_answer_failures(response, command.correlation_id))
            finally:
                await wiring.cleanup()
        finally:
            await bus.close()
    except Exception as exc:
        failures.append(f"{type(exc).__name__}: {exc}")

    if failures:
        reason = "; ".join(failures)
        return ModelRepairRequestOutcome(
            requests_sent=sent,
            status=f"not_answered: {reason}",
            failure=f"repair request has no completed answer: {reason}",
        )
    return ModelRepairRequestOutcome(requests_sent=sent, status=f"answered:{sent}")


def _answer_failures(response: dict[str, object], correlation: UUID) -> list[str]:
    """Why a reply on the completed topic is not a completed answer to this request."""
    payload = response.get("payload", response)
    if not isinstance(payload, dict):
        return ["the delegation reply is not an object"]
    seen = payload.get("correlation_id", response.get("correlation_id"))
    if str(seen) != str(correlation):
        return ["the delegation reply correlation does not match the request"]
    reason = payload.get("failure_reason")
    if isinstance(reason, str) and reason:
        return [reason]
    content = payload.get("content")
    if not isinstance(content, str) or not content.strip():
        return ["the delegation returned no content"]
    return []


__all__ = ["handle_repair_requests"]
