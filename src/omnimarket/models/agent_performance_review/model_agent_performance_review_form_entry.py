# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Requests and replies for the native APR form host."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress,
)


class EnumAgentPerformanceReviewFormOperation(StrEnum):
    SERVE = "serve"
    START = "start"


class _FormOperationRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    deadline: Annotated[float, Field(strict=True, allow_inf_nan=False)] | None = None


class ModelAgentPerformanceReviewFormRequest(_FormOperationRequest):
    operation: Literal[
        EnumAgentPerformanceReviewFormOperation.SERVE,
        EnumAgentPerformanceReviewFormOperation.START,
    ]


# The lifecycle slice adds these operations to the form host's dispatch surface.
class ModelAgentPerformanceReviewFormInitRequest(_FormOperationRequest):
    operation: Literal["init"] = "init"
    data_dir: Path | None = None
    overlay_out: Path | None = None


class ModelAgentPerformanceReviewFormStartRequest(_FormOperationRequest):
    operation: Literal["start"] = "start"


class ModelAgentPerformanceReviewFormStatusRequest(_FormOperationRequest):
    operation: Literal["status"] = "status"


class ModelAgentPerformanceReviewFormStopRequest(_FormOperationRequest):
    operation: Literal["stop"] = "stop"


class ModelAgentPerformanceReviewFormResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    status: str = Field(min_length=1, strict=True)
    address: ModelAgentPerformanceReviewFormAddress | None = None
