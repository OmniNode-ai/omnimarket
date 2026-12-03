# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Coordinate the finish mutation and the local review address."""

from __future__ import annotations

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
    ModelAgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormRequest,
    ModelAgentPerformanceReviewFormResult,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreFinishTaskRequest,
    ModelAgentPerformanceReviewStoreFinishTaskResult,
    ModelAgentPerformanceReviewStoreRequest,
    ModelAgentPerformanceReviewStoreReviewTokenRequest,
    ModelAgentPerformanceReviewStoreReviewTokenResult,
)
from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.models.model_agent_performance_review_finish import (
    ModelAgentPerformanceReviewFinishResult,
)
from omnimarket.protocols.protocol_agent_performance_review_form_host import (
    ProtocolAgentPerformanceReviewFormHost,
)
from omnimarket.protocols.protocol_agent_performance_review_store import (
    ProtocolAgentPerformanceReviewStore,
)
from omnimarket.protocols.protocol_call_deadline import ProtocolCallDeadline


def _error(code: EnumAgentPerformanceReviewErrorCode) -> AgentPerformanceReviewError:
    return AgentPerformanceReviewError(ModelAgentPerformanceReviewError(code=code))


class HandlerAgentPerformanceReviewFinishTask:
    def __init__(
        self,
        *,
        store: ProtocolAgentPerformanceReviewStore,
        form_host: ProtocolAgentPerformanceReviewFormHost,
        clock: ProtocolClock,
        deadline: ProtocolCallDeadline,
    ) -> None:
        self._store, self._form_host, self._clock, self._deadline = (
            store,
            form_host,
            clock,
            deadline,
        )

    def handle(
        self, request: ModelAgentPerformanceReviewFinishRequest
    ) -> ModelAgentPerformanceReviewFinishResult:
        try:
            expires_at = self._deadline.expires_at()
        except AgentPerformanceReviewError:
            raise
        except TimeoutError:
            raise _error(EnumAgentPerformanceReviewErrorCode.TIMEOUT) from None
        except Exception:
            raise _error(
                EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
            ) from None
        try:
            mutation = self._store.handle(
                ModelAgentPerformanceReviewStoreRequest(
                    body=ModelAgentPerformanceReviewStoreFinishTaskRequest(
                        request=request, now=self._clock.now(), deadline=expires_at
                    )
                )
            )
            if not isinstance(
                mutation.body, ModelAgentPerformanceReviewStoreFinishTaskResult
            ):
                raise _error(EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE)
        except AgentPerformanceReviewError:
            raise
        except Exception:
            raise _error(
                EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
            ) from None
        try:
            form = self._form_host.handle(
                ModelAgentPerformanceReviewFormRequest(
                    operation="start", deadline=expires_at
                )
            )
            if (
                not isinstance(form, ModelAgentPerformanceReviewFormResult)
                or not form.status
                or form.address is None
            ):
                raise _error(EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE)
        except AgentPerformanceReviewError:
            raise
        except Exception:
            raise _error(
                EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
            ) from None
        try:
            token = self._store.handle(
                ModelAgentPerformanceReviewStoreRequest(
                    body=ModelAgentPerformanceReviewStoreReviewTokenRequest(
                        task_id=mutation.body.task.task_id, deadline=expires_at
                    )
                )
            )
            if not isinstance(
                token.body, ModelAgentPerformanceReviewStoreReviewTokenResult
            ):
                raise _error(EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE)
        except AgentPerformanceReviewError:
            raise
        except Exception:
            raise _error(
                EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
            ) from None
        return ModelAgentPerformanceReviewFinishResult.from_task(
            mutation.body.task, address=form.address, token=token.body.token
        )
