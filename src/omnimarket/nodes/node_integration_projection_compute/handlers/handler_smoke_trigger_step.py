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
from omnimarket.nodes.node_integration_projection_compute.smoke_trigger_step import (
    plan_smoke_trigger,
)


class HandlerSmokeTriggerStep:
    """``handle(request) -> result``."""

    def handle(self, request: ModelSmokeTriggerRequest) -> ModelSmokeTriggerResult:
        return plan_smoke_trigger(request)


__all__ = ["HandlerSmokeTriggerStep"]
