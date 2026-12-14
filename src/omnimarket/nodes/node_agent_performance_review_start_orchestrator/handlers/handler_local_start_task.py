# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dispatch a runtime request through the configured local APR installation."""

from threading import Lock

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    ModelAgentPerformanceReviewTerminalFailure,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.nodes.node_agent_performance_review_start_orchestrator.models.model_agent_performance_review_start import (
    ModelAgentPerformanceReviewStartResult,
)
from omnimarket.nodes.node_agent_performance_review_start_orchestrator.task_coordination import (
    StartTaskCoordination,
)


class HandlerLocalStartTask:
    """Bind configured providers once, after runtime discovery."""

    def __init__(self) -> None:
        self._handler: StartTaskCoordination | None = None
        self._provider_lock = Lock()

    def handle(
        self, request: ModelAgentPerformanceReviewStartRequest
    ) -> (
        ModelAgentPerformanceReviewStartResult
        | ModelAgentPerformanceReviewTerminalFailure
    ):
        try:
            with self._provider_lock:
                if self._handler is None:
                    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
                        build_start,
                    )

                    self._handler = build_start()
                handler = self._handler
            return handler.handle(request)
        except AgentPerformanceReviewError as error:
            return ModelAgentPerformanceReviewTerminalFailure(
                terminal_failure_cause=error.error.code,
                error=error.error,
            )
