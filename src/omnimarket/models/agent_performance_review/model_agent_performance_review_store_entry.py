# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed requests and replies at the native APR store boundary."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, StrictInt

from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewCard,
    ModelAgentPerformanceReviewExportLine,
    ModelAgentPerformanceReviewTask,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    AgentPerformanceReviewTaskId,
    ModelAgentPerformanceReviewFinishRequest,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewSkip,
    ModelAgentPerformanceReviewSubmission,
)


class EnumAgentPerformanceReviewStoreOperation(StrEnum):
    OPEN = "open"
    START_TASK = "start_task"
    FINISH_TASK = "finish_task"
    REVIEW_TOKEN = "review_token"
    CARD = "card"
    SAVE_REVIEW = "save_review"
    EXPORT = "export"


class _StoreEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class _StoreOperationRequest(_StoreEntry):
    # Absolute monotonic deadline shared by all blocking parts of this call.
    deadline: Annotated[float, Field(strict=True, allow_inf_nan=False)] | None = None


class ModelAgentPerformanceReviewStoreOpenRequest(_StoreOperationRequest):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.OPEN] = (
        EnumAgentPerformanceReviewStoreOperation.OPEN
    )


class ModelAgentPerformanceReviewStoreOpenResult(_StoreEntry):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.OPEN] = (
        EnumAgentPerformanceReviewStoreOperation.OPEN
    )
    schema_version: StrictInt = Field(ge=1)


class ModelAgentPerformanceReviewStoreStartTaskRequest(_StoreOperationRequest):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.START_TASK] = (
        EnumAgentPerformanceReviewStoreOperation.START_TASK
    )
    request: ModelAgentPerformanceReviewStartRequest
    now: AwareDatetime


class ModelAgentPerformanceReviewStoreStartTaskResult(_StoreEntry):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.START_TASK] = (
        EnumAgentPerformanceReviewStoreOperation.START_TASK
    )
    task: ModelAgentPerformanceReviewTask


class ModelAgentPerformanceReviewStoreFinishTaskRequest(_StoreOperationRequest):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.FINISH_TASK] = (
        EnumAgentPerformanceReviewStoreOperation.FINISH_TASK
    )
    request: ModelAgentPerformanceReviewFinishRequest
    now: AwareDatetime


class ModelAgentPerformanceReviewStoreFinishTaskResult(_StoreEntry):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.FINISH_TASK] = (
        EnumAgentPerformanceReviewStoreOperation.FINISH_TASK
    )
    task: ModelAgentPerformanceReviewTask


class ModelAgentPerformanceReviewStoreReviewTokenRequest(_StoreOperationRequest):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.REVIEW_TOKEN] = (
        EnumAgentPerformanceReviewStoreOperation.REVIEW_TOKEN
    )
    task_id: AgentPerformanceReviewTaskId


class ModelAgentPerformanceReviewStoreReviewTokenResult(_StoreEntry):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.REVIEW_TOKEN] = (
        EnumAgentPerformanceReviewStoreOperation.REVIEW_TOKEN
    )
    token: SecretStr


class ModelAgentPerformanceReviewStoreCardRequest(_StoreOperationRequest):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.CARD] = (
        EnumAgentPerformanceReviewStoreOperation.CARD
    )
    token: SecretStr


class ModelAgentPerformanceReviewStoreCardResult(_StoreEntry):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.CARD] = (
        EnumAgentPerformanceReviewStoreOperation.CARD
    )
    card: ModelAgentPerformanceReviewCard | None


class ModelAgentPerformanceReviewStoreSaveReviewRequest(_StoreOperationRequest):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.SAVE_REVIEW] = (
        EnumAgentPerformanceReviewStoreOperation.SAVE_REVIEW
    )
    token: SecretStr
    submission: ModelAgentPerformanceReviewSubmission | ModelAgentPerformanceReviewSkip
    now: AwareDatetime


class ModelAgentPerformanceReviewStoreSaveReviewResult(_StoreEntry):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.SAVE_REVIEW] = (
        EnumAgentPerformanceReviewStoreOperation.SAVE_REVIEW
    )
    task: ModelAgentPerformanceReviewTask


class ModelAgentPerformanceReviewStoreExportRequest(_StoreOperationRequest):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.EXPORT] = (
        EnumAgentPerformanceReviewStoreOperation.EXPORT
    )
    after_task_id: AgentPerformanceReviewTaskId | None = None
    limit: StrictInt = Field(ge=1, le=1000)


class ModelAgentPerformanceReviewStoreExportResult(_StoreEntry):
    operation: Literal[EnumAgentPerformanceReviewStoreOperation.EXPORT] = (
        EnumAgentPerformanceReviewStoreOperation.EXPORT
    )
    lines: tuple[ModelAgentPerformanceReviewExportLine, ...]
    next_after_task_id: AgentPerformanceReviewTaskId | None


class ModelAgentPerformanceReviewStoreRequest(_StoreEntry):
    body: Annotated[
        ModelAgentPerformanceReviewStoreOpenRequest
        | ModelAgentPerformanceReviewStoreStartTaskRequest
        | ModelAgentPerformanceReviewStoreFinishTaskRequest
        | ModelAgentPerformanceReviewStoreReviewTokenRequest
        | ModelAgentPerformanceReviewStoreCardRequest
        | ModelAgentPerformanceReviewStoreSaveReviewRequest
        | ModelAgentPerformanceReviewStoreExportRequest,
        Field(discriminator="operation"),
    ]


class ModelAgentPerformanceReviewStoreResult(_StoreEntry):
    body: Annotated[
        ModelAgentPerformanceReviewStoreOpenResult
        | ModelAgentPerformanceReviewStoreStartTaskResult
        | ModelAgentPerformanceReviewStoreFinishTaskResult
        | ModelAgentPerformanceReviewStoreReviewTokenResult
        | ModelAgentPerformanceReviewStoreCardResult
        | ModelAgentPerformanceReviewStoreSaveReviewResult
        | ModelAgentPerformanceReviewStoreExportResult,
        Field(discriminator="operation"),
    ]
