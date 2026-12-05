# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Public error details for the APR tools and review form."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


class EnumAgentPerformanceReviewErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    REQUEST_CONFLICT = "request_conflict"
    TASK_NOT_FOUND = "task_not_found"
    TASK_NOT_FINISHED = "task_not_finished"
    REVIEW_EXISTS = "review_exists"
    STALE_CARD = "stale_card"
    STORE_UNAVAILABLE = "store_unavailable"
    FORM_HOST_UNAVAILABLE = "form_host_unavailable"
    TIMEOUT = "timeout"


_MESSAGES = {
    EnumAgentPerformanceReviewErrorCode.INVALID_REQUEST: "The request is invalid.",
    EnumAgentPerformanceReviewErrorCode.REQUEST_CONFLICT: "The request conflicts with a previous request.",
    EnumAgentPerformanceReviewErrorCode.TASK_NOT_FOUND: "The task could not be found.",
    EnumAgentPerformanceReviewErrorCode.TASK_NOT_FINISHED: "The task is still in progress.",
    EnumAgentPerformanceReviewErrorCode.REVIEW_EXISTS: "This task already has a saved review.",
    EnumAgentPerformanceReviewErrorCode.STALE_CARD: "The task changed. Reopen the review before saving.",
    EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE: "The review store is unavailable.",
    EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE: "The review form is unavailable.",
    EnumAgentPerformanceReviewErrorCode.TIMEOUT: "The operation timed out.",
}

# Allow schema paths to submitted fields, including array indexes. Paths never
# carry the rejected value or a caller-supplied unknown property name.
_FieldPath = Annotated[
    str,
    StringConstraints(
        pattern=(
            r"^(?:request_id|title|goal|category|runtime|baseline_source|baseline_missing|"
            r"parent_task_id|task_id|event_id|result|interrupted|goal_met|revision|skip|"
            r"(?:success_criteria|failure_reasons)(?:\[[0-9]+\])?|"
            r"ratings(?:\.(?:run_overall|quality|speed|resource_efficiency))?|"
            r"run_details(?:\.(?:source|model|tools(?:\[[0-9]+\])?|"
            r"resources(?:\[[0-9]+\](?:\.(?:name|value|unit))?)?))?)$"
        )
    ),
]


class ModelAgentPerformanceReviewError(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    code: EnumAgentPerformanceReviewErrorCode
    message: str = Field(default_factory=lambda fields: _MESSAGES[fields["code"]])
    field_paths: tuple[_FieldPath, ...] = ()

    @model_validator(mode="after")
    def _require_public_message(self) -> Self:
        if self.message != _MESSAGES[self.code]:
            raise ValueError("The message must match the error code.")
        return self


class AgentPerformanceReviewError(Exception):
    """Carry the typed public error across APR handlers."""

    def __init__(self, error: ModelAgentPerformanceReviewError) -> None:
        super().__init__(error.message)
        self.error = error


class ModelAgentPerformanceReviewTerminalFailure(BaseModel):
    """A public APR error that the dispatcher routes to the failure topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    terminal_failure_cause: EnumAgentPerformanceReviewErrorCode
    error: ModelAgentPerformanceReviewError
