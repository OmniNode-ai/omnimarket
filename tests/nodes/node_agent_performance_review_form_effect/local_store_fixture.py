# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Test composition for the review form against a real, disposable native store."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock
from pydantic import SecretStr

import omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry as entry
from omnimarket.models.agent_performance_review.enum_agent_performance_review_category import (
    EnumAgentPerformanceReviewCategory,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_run_details import (
    ModelAgentPerformanceReviewRunDetails,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.dispatch import (
    dispatch_store_request,
)
from omnimarket.protocols.protocol_agent_performance_review_store import (
    ProtocolAgentPerformanceReviewStore,
)


class LocalSQLiteStore:
    def __init__(self, data_dir: Path, *, clock: ProtocolClock) -> None:
        self.clock = clock
        self.overlay = ModelAgentPerformanceReviewStoreOverlay(
            data_dir=data_dir, sqlite_busy_timeout_ms=3000
        )
        self._closed = False

    def handle(
        self, request: entry.ModelAgentPerformanceReviewStoreRequest
    ) -> entry.ModelAgentPerformanceReviewStoreResult:
        if self._closed:
            raise RuntimeError("The test store is closed")
        return dispatch_store_request(request, overlay=self.overlay, clock=self.clock)

    def close(self) -> None:
        self._closed = True


def seed_review(
    store: ProtocolAgentPerformanceReviewStore,
    *,
    request_id: str,
    title: str,
    goal: str,
    result: str,
    run_details: ModelAgentPerformanceReviewRunDetails | None = None,
) -> SecretStr:
    """Finish a synthetic task through the protocol and return its durable review token."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    started = store.handle(
        entry.ModelAgentPerformanceReviewStoreRequest(
            body=entry.ModelAgentPerformanceReviewStoreStartTaskRequest(
                now=now,
                request=ModelAgentPerformanceReviewStartRequest(
                    request_id=request_id,
                    title=title,
                    goal=goal,
                    success_criteria=("Check the result against the goal.",),
                    category=EnumAgentPerformanceReviewCategory.WRITING,
                ),
            )
        )
    ).body
    assert isinstance(started, entry.ModelAgentPerformanceReviewStoreStartTaskResult)
    task_id = started.task.task_id
    store.handle(
        entry.ModelAgentPerformanceReviewStoreRequest(
            body=entry.ModelAgentPerformanceReviewStoreFinishTaskRequest(
                now=now,
                request=ModelAgentPerformanceReviewFinishRequest(
                    task_id=task_id,
                    event_id="finish",
                    result=result,
                    run_details=run_details,
                ),
            )
        )
    )
    found = store.handle(
        entry.ModelAgentPerformanceReviewStoreRequest(
            body=entry.ModelAgentPerformanceReviewStoreReviewTokenRequest(
                task_id=task_id
            )
        )
    ).body
    assert isinstance(found, entry.ModelAgentPerformanceReviewStoreReviewTokenResult)
    return found.token
