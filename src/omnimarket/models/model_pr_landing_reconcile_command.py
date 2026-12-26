# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The per-row reading prompt the tick publishes and the landing orchestrator consumes."""

from __future__ import annotations

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.events.pr_landing.model_pr_landing_observation import (
    REPOSITORY_PATTERN,
    fill_landing_key,
    landing_key,
)


class ModelPrLandingReconcileCommand(BaseModel):
    """Reconcile one landing row: read the PR, apply any expired bound, drain the outbox.

    Published once per non-terminal row (PARKED included) on the tick's
    interval. The orchestrator answers with a conditional ``read_pr_state``,
    so an unchanged PR costs no quota (section 6).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(..., pattern=REPOSITORY_PATTERN)
    pr_number: int = Field(..., ge=1)
    landing_key: str = Field(..., description="``owner/repo#123``, the state_io key.")
    requested_at: datetime = Field(
        ..., description="The tick's time; the orchestrator reads no clock."
    )
    tick_id: str = Field(
        ..., min_length=1, description="The tick that produced this prompt, for dedup."
    )

    @model_validator(mode="before")
    @classmethod
    def _derive_landing_key(cls, data: object) -> object:
        return fill_landing_key(data)

    @field_validator("requested_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            msg = "requested_at must be timezone-aware"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _key_matches(self) -> Self:
        if self.landing_key != landing_key(self.repository, self.pr_number):
            msg = "landing_key disagrees with repository and pr_number"
            raise ValueError(msg)
        return self


__all__: list[str] = ["ModelPrLandingReconcileCommand"]
