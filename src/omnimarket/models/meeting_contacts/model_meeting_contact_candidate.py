# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One outside meeting attendee, as the filter emits and the plan reads it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelMeetingContactCandidate(BaseModel):
    """An outside person, identified by a lower-cased email address."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    email: str = Field(..., min_length=3)
    display_name: str = ""
