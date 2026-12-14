# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The trigger step a reading lane takes to start an event-driven node (OMN-22478).

Pure: no clock, no state, no I/O. A node's declared ``smoke_request`` plus a payload of exactly its declared shape
becomes the command (topic, tenant role, principal reference, payload) the lane publishes. A node with no cell, or a
payload that does not match the shape, is refused with the reason; nothing is guessed.
"""

from __future__ import annotations

from omnimarket.models.integration_reading import (
    ModelSmokeTriggerRequest,
    ModelSmokeTriggerResult,
)


class HandlerSmokeTriggerStep:
    """``handle(request) -> result``."""

    def handle(self, request: ModelSmokeTriggerRequest) -> ModelSmokeTriggerResult:
        cell = request.smoke_request
        if cell is None:
            return ModelSmokeTriggerResult(
                startable=False,
                refusal=f"{request.node} declares no smoke_request; it has no trigger step",
            )
        declared = set(cell.payload_shape)
        sent = set(request.payload)
        problems: list[str] = []
        if declared - sent:
            problems.append(f"payload missing: {', '.join(sorted(declared - sent))}")
        if sent - declared:
            problems.append(
                f"payload has undeclared: {', '.join(sorted(sent - declared))}"
            )
        if problems:
            return ModelSmokeTriggerResult(startable=False, refusal="; ".join(problems))
        return ModelSmokeTriggerResult(
            startable=True,
            topic=cell.topic,
            tenant_role=cell.tenant_role,
            service_principal_ref=cell.service_principal_ref,
            payload=dict(request.payload),
            correlation_id=request.correlation_id,
        )


__all__ = ["HandlerSmokeTriggerStep"]
