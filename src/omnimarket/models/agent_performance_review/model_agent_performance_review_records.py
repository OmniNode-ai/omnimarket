# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Task state as persisted, shown to the reviewer, and exported as local JSONL."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    model_validator,
)

from omnimarket.models.agent_performance_review.model_agent_performance_review_receipt_ref import (
    ModelAgentPerformanceReviewReceiptRef,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    AgentPerformanceReviewSuccessCriterion,
    AgentPerformanceReviewTaskId,
    AgentPerformanceReviewTaskText,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewHumanReviewV1,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_run_details import (
    ModelAgentPerformanceReviewRunDetails,
)


class EnumAgentPerformanceReviewTaskStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    INTERRUPTED = "interrupted"
    AWAITING_REVIEW = "awaiting_review"
    REVIEWED = "reviewed"


class _ReviewState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    status: EnumAgentPerformanceReviewTaskStatus
    revision: StrictInt = Field(ge=1)
    result: AgentPerformanceReviewTaskText | None = None
    run_details: ModelAgentPerformanceReviewRunDetails | None = None
    review: ModelAgentPerformanceReviewHumanReviewV1 | None = None

    @model_validator(mode="after")
    def _review_matches_status(self) -> Self:
        if (self.status == EnumAgentPerformanceReviewTaskStatus.REVIEWED) != (
            self.review is not None
        ):
            raise ValueError(
                "Only reviewed tasks carry a saved review, and each reviewed task requires one."
            )
        return self


class ModelAgentPerformanceReviewTask(
    ModelAgentPerformanceReviewStartRequest, _ReviewState
):
    task_id: AgentPerformanceReviewTaskId
    created_at: AwareDatetime
    updated_at: AwareDatetime
    delegation_receipt: ModelAgentPerformanceReviewReceiptRef | None = None

    @model_validator(mode="after")
    def _receipt_belongs_to_a_saved_review(self) -> Self:
        receipt = self.delegation_receipt
        if receipt is not None and (
            self.review is None
            or receipt.correlation_id != self.delegation_correlation_id
        ):
            raise ValueError(
                "A receipt attaches only to the saved review of its own delegation."
            )
        return self


class ModelAgentPerformanceReviewCard(_ReviewState):
    title: AgentPerformanceReviewTaskText
    goal: AgentPerformanceReviewTaskText
    success_criteria: tuple[AgentPerformanceReviewSuccessCriterion, ...] = Field(
        min_length=1, max_length=200
    )


class ModelAgentPerformanceReviewExportLine(ModelAgentPerformanceReviewTask):
    """One task with its saved review, its skips, or both."""

    rubric_version: Literal["v1"] = "v1"
    skip_count: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def _has_review_or_skips(self) -> Self:
        if self.review is None and self.skip_count == 0:
            raise ValueError(
                "An exported task requires a saved review or a recorded skip."
            )
        return self
