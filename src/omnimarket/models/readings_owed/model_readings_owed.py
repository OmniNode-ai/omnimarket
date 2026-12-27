# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One requirement owed a lab reading, and one finished closer run's list of them (OMN-28330)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelReadingOwed(BaseModel):
    """One requirement that only a lab reading stands between and its ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    label: str
    criterion_hash: str
    repositories: tuple[str, ...]
    criterion_text: str = Field(
        default="", description="The requirement's own words, as the ticket holds them."
    )
    merged_changes: tuple[str, ...] = Field(
        default=(), description="<repo>@<sha> of the ticket's merged changes."
    )


class ModelReadingsOwedList(BaseModel):
    """What one finished closer run put on the bus."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    finished_at: AwareDatetime
    trigger: str
    readings_owed: tuple[ModelReadingOwed, ...]


__all__ = ["ModelReadingOwed", "ModelReadingsOwedList"]
