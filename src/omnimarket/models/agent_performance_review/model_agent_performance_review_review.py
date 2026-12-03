# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reviewer's answers, submitted revision, and persisted review or skip."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)


class EnumAgentPerformanceReviewGoalMet(StrEnum):
    YES = "yes"
    NO = "no"


class EnumAgentPerformanceReviewFailureReason(StrEnum):
    INCOMPLETE = "incomplete"
    MISSED_BRIEF = "missed_brief"
    INCORRECT = "incorrect"
    MISSING_TOOL = "missing_tool"


_Rating = Annotated[StrictInt, Field(ge=1, le=5)]


class ModelAgentPerformanceReviewRatings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    run_overall: _Rating
    quality: _Rating
    speed: _Rating
    resource_efficiency: _Rating


class _ReviewAnswers(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    goal_met: EnumAgentPerformanceReviewGoalMet
    failure_reasons: tuple[EnumAgentPerformanceReviewFailureReason, ...] = ()
    ratings: ModelAgentPerformanceReviewRatings

    @model_validator(mode="after")
    def _reasons_match_verdict(self) -> Self:
        if len(set(self.failure_reasons)) != len(self.failure_reasons):
            raise ValueError("Failure reasons must be unique.")
        if (
            self.goal_met == EnumAgentPerformanceReviewGoalMet.NO
            and not self.failure_reasons
        ):
            raise ValueError("A No verdict requires at least one failure reason.")
        if (
            self.goal_met == EnumAgentPerformanceReviewGoalMet.YES
            and self.failure_reasons
        ):
            raise ValueError("A Yes verdict cannot include failure reasons.")
        return self


class ModelAgentPerformanceReviewSubmission(_ReviewAnswers):
    revision: StrictInt = Field(ge=1)


class ModelAgentPerformanceReviewHumanReviewV1(_ReviewAnswers):
    rubric_version: Literal["v1"] = "v1"
    recorded_at: AwareDatetime


class ModelAgentPerformanceReviewSkip(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    skip: Literal[True]

    @field_validator("skip", mode="before")
    @classmethod
    def _require_boolean_true(cls, value: object) -> Literal[True]:
        # Literal[True] also accepts JSON numbers equal to True after parsing.
        if value is not True:
            raise ValueError("Skip requires the boolean true.")
        return True


class ModelAgentPerformanceReviewSkipRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    task_id: str = Field(min_length=1)
    recorded_at: AwareDatetime
    rubric_version: Literal["v1"] = "v1"
