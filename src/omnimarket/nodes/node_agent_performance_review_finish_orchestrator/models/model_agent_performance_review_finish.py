# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The finish tool's public reply for a local review."""

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictInt, StrictStr

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_receipt_ref import (
    ModelAgentPerformanceReviewReceiptRef,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    EnumAgentPerformanceReviewTaskStatus,
    ModelAgentPerformanceReviewTask,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    AgentPerformanceReviewTaskId,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewHumanReviewV1,
)


class ModelAgentPerformanceReviewFinishResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    task_id: AgentPerformanceReviewTaskId
    status: EnumAgentPerformanceReviewTaskStatus
    review_url: StrictStr = Field(min_length=1, repr=False)
    revision: StrictInt = Field(ge=1)
    review: ModelAgentPerformanceReviewHumanReviewV1 | None = None
    delegation_correlation_id: UUID | None = None
    delegation_receipt: ModelAgentPerformanceReviewReceiptRef | None = None

    @classmethod
    def from_task(
        cls,
        task: ModelAgentPerformanceReviewTask,
        *,
        address: ModelAgentPerformanceReviewFormAddress,
        token: SecretStr,
    ) -> Self:
        return cls(
            task_id=task.task_id,
            status=task.status,
            review_url=address.review_url(token),
            revision=task.revision,
            review=task.review,
            delegation_correlation_id=task.delegation_correlation_id,
            delegation_receipt=task.delegation_receipt,
        )
