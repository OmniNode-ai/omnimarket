# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Expected dispatches, what was observed for each, and the verdicts (OMN-26337)."""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EnumDispatchAnswer(StrEnum):
    """What came back for one dispatched event."""

    TYPED_OUTPUT = "typed-output"
    TYPED_ERROR = "typed-error"
    UNTYPED_ERROR = "untyped-error"
    NO_ANSWER = "no-answer"


class EnumDispatchFailure(StrEnum):
    """Why one dispatch does not pass."""

    NEVER_RETURNED = "never-returned"
    UNTYPED_ERROR = "untyped-error"
    #: Answered after the deadline, or with no measured time to hold against it.
    DEADLINE_MISSED = "deadline-missed"
    ORPHANED_DISPATCH = "orphaned-dispatch"


class ModelExpectedDispatch(BaseModel):
    """One generated event that was to be dispatched, and the deadline it carries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(min_length=1)
    deadline_ms: int = Field(gt=0)


class ModelDispatchObservation(BaseModel):
    """What the dispatching side saw for one event. Every reading is required: none defaults to good."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(min_length=1)
    answer: EnumDispatchAnswer
    #: Ms from the send to the answer; None when nothing answered or nothing was timed.
    elapsed_ms: int | None = Field(ge=0)
    #: Whether the runtime still holds this dispatch after abandoning it.
    orphaned: bool


class ModelHandlerExerciseVerdictRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected: tuple[ModelExpectedDispatch, ...]
    observed: tuple[ModelDispatchObservation, ...]

    @model_validator(mode="after")
    def _one_observation_per_expected_event(self) -> Self:
        expected = [e.event_id for e in self.expected]
        observed = [o.event_id for o in self.observed]
        if len(set(expected)) != len(expected):
            raise ValueError("an event is expected more than once")
        if len(set(observed)) != len(observed):
            raise ValueError("an event is observed more than once")
        if set(observed) - set(expected):
            raise ValueError("an observation names an event that was not expected")
        return self


class ModelDispatchVerdict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str
    passed: bool
    failures: tuple[EnumDispatchFailure, ...]


class ModelHandlerExerciseVerdictResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: True only when at least one event was expected and every one passed.
    passed: bool
    verdicts: tuple[ModelDispatchVerdict, ...]
