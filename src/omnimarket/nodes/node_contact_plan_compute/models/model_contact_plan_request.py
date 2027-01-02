# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request of the contact plan."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.meeting_contacts.model_meeting_contact_candidate import (
    ModelMeetingContactCandidate,
)


class ModelCrmContact(BaseModel):
    """One contact the CRM lookup returned. A missing value is an empty string."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contact_id: str = Field(..., min_length=1)
    email: str = Field(..., min_length=3)
    firstname: str = ""
    lastname: str = ""


class ModelContactPlanRequest(BaseModel):
    """The outside people and what the CRM already holds for them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidates: tuple[ModelMeetingContactCandidate, ...] = ()
    existing: tuple[ModelCrmContact, ...] = ()
    lookup_complete: bool = Field(
        ..., description="False when any CRM lookup was not read."
    )
