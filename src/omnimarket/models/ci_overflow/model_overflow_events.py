# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The events to the CI overflow reducer, told apart by kind."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.models.ci_overflow.enum_overflow_mode import EnumOverflowMode
from omnimarket.models.ci_overflow.enum_overflow_start import EnumOverflowStart
from omnimarket.models.ci_overflow.model_overflow_ask import ModelOverflowAsk
from omnimarket.models.ci_overflow.model_overflow_backlog import ModelOverflowBacklog
from omnimarket.models.ci_overflow.model_overflow_decision import ModelOverflowDecision
from omnimarket.models.ci_overflow.model_overflow_seen_run import ModelOverflowSeenRun
from omnimarket.models.ci_overflow.model_overflow_terms import ModelOverflowTerms


class ModelHostReported(BaseModel):
    """One host's reading with the terms in force when the event was sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["host_reported"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    host: str
    seen_at: AwareDatetime
    load_per_core: float
    cpu_pressure: float | None
    terms: ModelOverflowTerms


class ModelAsked(BaseModel):
    """A question received."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["asked"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    ask: ModelOverflowAsk
    start_limit_seconds: int
    max_age_seconds: int


class ModelBacklogRead(BaseModel):
    """The waiting runs read for one question."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["backlog_read"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    ask_id: UUID
    backlog: ModelOverflowBacklog


class ModelDecided(BaseModel):
    """A decision with the values in force when it was routed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["decided"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    decision: ModelOverflowDecision
    mode: EnumOverflowMode
    day_limit: int
    start_limit_seconds: int
    caller_gone_seconds: int
    overload_hold_seconds: int
    terms: ModelOverflowTerms


class ModelStartAnswered(BaseModel):
    """What became of the start request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["start_answered"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    ask_id: UUID
    start: EnumOverflowStart


class ModelRunsSeen(BaseModel):
    """Outside runs seen in one read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["runs_seen"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    runs: tuple[ModelOverflowSeenRun, ...]
    micro_usd_per_minute: int


class ModelReportRead(BaseModel):
    """The names of the unexpired reports of one run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["report_read"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    ask_id: UUID
    run_id: int
    names: tuple[str, ...]
    is_complete: bool


class ModelTimePassed(BaseModel):
    """A look at the clock, as an event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["time_passed"]
    entity_id: Literal["ci_overflow"]
    correlation_id: UUID
    at: AwareDatetime
    start_limit_seconds: int
    finish_limit_seconds: int
    caller_gone_seconds: int
    outside_lifetime_minutes: int
    keep_minutes: int


ModelOverflowEvent = Annotated[
    ModelHostReported
    | ModelAsked
    | ModelBacklogRead
    | ModelDecided
    | ModelStartAnswered
    | ModelRunsSeen
    | ModelReportRead
    | ModelTimePassed,
    Field(discriminator="kind"),
]

__all__ = [
    "ModelAsked",
    "ModelBacklogRead",
    "ModelDecided",
    "ModelHostReported",
    "ModelOverflowEvent",
    "ModelReportRead",
    "ModelRunsSeen",
    "ModelStartAnswered",
    "ModelTimePassed",
]
