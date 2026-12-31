# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Caller supplies only current, independently authorized assignments."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import (
    Text,
)


class ModelAssignment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    message_id: UUID
    ticket: Text
    owner: Text
    rank: int = Field(ge=1)
    step: Text
    needs_lab: bool
    state: Literal["ready", "active", "blocked", "finished"]


class ModelWorkWindow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    actor: Text
    lab_hold: bool
    job_available: Text | None = None
    last_completed: UUID | None = None
    assignments: tuple[ModelAssignment, ...] = ()

    @model_validator(mode="after")
    def no_duplicates(self) -> Self:
        if len({a.message_id for a in self.assignments}) != len(self.assignments):
            raise ValueError("duplicate assignment ID")
        if (
            sum(a.state == "active" and a.owner == self.actor for a in self.assignments)
            > 1
        ):
            raise ValueError("multiple active assignments for one actor")
        return self


class ModelWorkDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    mode: Literal["primary", "independent", "seek_assignment", "intervene", "complete"]
    step: Text
    resume_on: Text | None = None
    message_id: UUID | None = None
    ticket: Text
    key: Text
