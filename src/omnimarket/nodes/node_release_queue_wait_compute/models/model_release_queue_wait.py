# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the release queue wait reading (OMN-28147).

The request carries job rows a fetching side already recorded and the time the reading is taken at.
``queued_at`` is the ``created_at`` of a job of the gateway's ``run_jobs`` read (``ModelRunJob``).
"""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from omnimarket.models.model_reading import EnumReadingVerdict


class EnumBoundSource(StrEnum):
    CONTRACT = "contract"
    OVERRIDE = "override"


class ModelRecordedJob(BaseModel):
    """One recorded job; ``started_at`` is None (or empty text) while no runner has taken it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(min_length=1)
    job: str = Field(min_length=1)
    labels: tuple[str, ...] = ()
    runner_group: str | None = None
    queued_at: AwareDatetime
    started_at: AwareDatetime | None = None
    status: str | None = Field(
        default=None,
        description="The job status of the read; GitHub fills a start time on a job that is still queued.",
    )

    @field_validator("started_at", mode="before")
    @classmethod
    def _empty_is_not_started(cls, value: object) -> object:
        return None if value == "" else value


class ModelReleaseQueueWaitRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    jobs: tuple[ModelRecordedJob, ...]
    now: AwareDatetime
    wait_bound_override_seconds: float | None = Field(
        default=None,
        gt=0,
        description="The settings store's bound, read by the caller; None keeps the contract's bound.",
    )


class ModelReleaseJobWait(BaseModel):
    """One release job and how long it waited, or has waited so far."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    job: str
    started: bool
    waited_seconds: float
    verdict: EnumReadingVerdict


class ModelReleaseQueueWaitResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    verdict: EnumReadingVerdict
    bound_seconds: float
    bound_source: EnumBoundSource
    jobs: tuple[ModelReleaseJobWait, ...] = ()
    overdue: tuple[ModelReleaseJobWait, ...] = ()
