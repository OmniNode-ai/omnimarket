# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed native store effect backed by local SQLite."""

from threading import Lock

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreRequest,
    ModelAgentPerformanceReviewStoreResult,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.dispatch import (
    dispatch_store_request,
)


class HandlerAgentPerformanceReviewStore:
    def __init__(
        self, *, overlay: ModelAgentPerformanceReviewStoreOverlay, clock: ProtocolClock
    ) -> None:
        self._overlay = overlay
        self._clock = clock
        self._state_lock = Lock()
        self._closed = False

    def handle(
        self, request: ModelAgentPerformanceReviewStoreRequest
    ) -> ModelAgentPerformanceReviewStoreResult:
        with self._state_lock:
            if self._closed:
                raise RuntimeError("The review store is closed")
        return dispatch_store_request(request, overlay=self._overlay, clock=self._clock)

    def close(self) -> None:
        """Stop admitting requests; each already-started call owns its connection."""
        with self._state_lock:
            self._closed = True
