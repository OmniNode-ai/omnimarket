# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared start and finish inputs for a single reviewed task."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
)

from omnimarket.models.agent_performance_review.enum_agent_performance_review_category import (
    EnumAgentPerformanceReviewCategory,
)
from omnimarket.models.agent_performance_review.enum_agent_performance_review_source import (
    EnumAgentPerformanceReviewSource,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_run_details import (
    ModelAgentPerformanceReviewRunDetails,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_secret_patterns import (
    credential_free_text,
)

_EventId = Annotated[
    str,
    StringConstraints(strict=True, pattern=r"^[A-Za-z0-9._:-]{1,128}$"),
    AfterValidator(credential_free_text),
]
AgentPerformanceReviewTaskText = Annotated[
    str,
    StringConstraints(
        strict=True, strip_whitespace=True, min_length=1, max_length=4000
    ),
    AfterValidator(credential_free_text),
]
AgentPerformanceReviewSuccessCriterion = Annotated[
    str,
    StringConstraints(strict=True, min_length=1, max_length=4000, pattern=r"\S"),
    AfterValidator(str.strip),
    AfterValidator(credential_free_text),
]

AgentPerformanceReviewTaskId = Annotated[
    str,
    StringConstraints(strict=True, pattern=r"^[A-Za-z0-9._:-]{1,256}$"),
    AfterValidator(credential_free_text),
]


class ModelAgentPerformanceReviewStartRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    request_id: _EventId
    title: AgentPerformanceReviewTaskText
    goal: AgentPerformanceReviewTaskText
    success_criteria: tuple[AgentPerformanceReviewSuccessCriterion, ...] = Field(
        min_length=1, max_length=200
    )
    category: EnumAgentPerformanceReviewCategory
    runtime: (
        Annotated[
            str,
            StringConstraints(strict=True, strip_whitespace=True, max_length=512),
            AfterValidator(credential_free_text),
        ]
        | None
    ) = None
    baseline_source: EnumAgentPerformanceReviewSource = (
        EnumAgentPerformanceReviewSource.AGENT_REPORTED
    )
    baseline_missing: StrictBool = False
    parent_task_id: (
        Annotated[
            str,
            StringConstraints(
                strict=True, strip_whitespace=True, min_length=1, max_length=128
            ),
            AfterValidator(credential_free_text),
        ]
        | None
    ) = None
    delegation_correlation_id: UUID | None = Field(
        default=None,
        description="correlation_id of the onex delegate run, if the task was delegated.",
    )


class ModelAgentPerformanceReviewFinishRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    task_id: AgentPerformanceReviewTaskId
    event_id: _EventId
    result: AgentPerformanceReviewTaskText
    interrupted: StrictBool = False
    run_details: ModelAgentPerformanceReviewRunDetails | None = None
