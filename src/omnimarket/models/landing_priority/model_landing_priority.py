# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing order and the ready limit of each repository, read from the settings store (overlay ``landing_priority``, OMN-27100)."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

_FROZEN = ConfigDict(frozen=True, extra="forbid")

TicketId = Annotated[str, Field(pattern=r"^OMN-\d+$")]
Count = Annotated[int, Field(ge=1)]


class ModelLandingPriorityClass(BaseModel):
    """One class of changes: those whose ticket is one of ``tickets`` or sits under one."""

    model_config = _FROZEN

    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    tickets: tuple[TicketId, ...] = Field(
        description="Root tickets. Empty for the last class only, which takes every other change."
    )
    opens_ready: StrictBool = Field(
        description="Whether a new change of this class may open ready for review."
    )


class ModelRepositoryReadyLimit(BaseModel):
    """How many of our changes one repository keeps ready, and how fast that is reached."""

    model_config = _FROZEN

    ready: Count
    drafts_per_pass: Count
    returns_per_pass: Count


class ModelLandingPriority(BaseModel):
    """The store holds the only values; no contract, code or environment carries a default."""

    model_config = _FROZEN

    act: StrictBool = Field(description="False: decide and report, write nothing.")
    authors: tuple[str, ...] = Field(
        min_length=1, description="The logins whose changes may be moved."
    )
    classes: tuple[ModelLandingPriorityClass, ...] = Field(
        min_length=1, description="Highest first."
    )
    repositories: dict[str, ModelRepositoryReadyLimit] = Field(min_length=1)
    label: str = Field(
        min_length=1,
        description="Marks a draft this limit made; only a draft that carries it is brought back.",
    )
    near_end_pending: int = Field(
        ge=0,
        description="A run with no red check and at most this many unfinished ones is near its end.",
    )
    state_max_age_seconds: Count
    ticket_max_age_seconds: Count
    ticket_max_depth: Count
    hold_window_hours: Count
    bus_lane: str = Field(min_length=1)
    bus_timeout_seconds: Count

    @model_validator(mode="after")
    def _one_class_per_ticket(self) -> Self:
        names = [c.name for c in self.classes]
        if len(names) != len(set(names)):
            raise ValueError("a class name is listed twice")
        if self.classes[-1].tickets or not all(c.tickets for c in self.classes[:-1]):
            raise ValueError(
                "every class but the last names its tickets; the last names none and takes the rest"
            )
        tickets = [t for c in self.classes for t in c.tickets]
        if len(tickets) != len(set(tickets)):
            raise ValueError("a ticket is listed under two classes")
        return self


__all__ = [
    "ModelLandingPriority",
    "ModelLandingPriorityClass",
    "ModelRepositoryReadyLimit",
]
