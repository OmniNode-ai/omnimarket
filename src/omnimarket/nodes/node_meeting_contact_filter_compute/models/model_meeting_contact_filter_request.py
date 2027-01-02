# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request of the meeting contact filter."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelMeetingAttendee(BaseModel):
    """One attendee as the calendar reading gives it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    email: str = ""
    display_name: str = ""
    response_status: str = ""
    is_resource: bool = False
    is_group: bool = False


class ModelMeetingContactFilterRequest(BaseModel):
    """Attendees of the meetings read, and who counts as inside."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    attendees: tuple[ModelMeetingAttendee, ...] = ()
    company_domain: str = Field(..., min_length=1)
    operator_email: str = Field(..., min_length=3)
    attendees_read_complete: bool = Field(
        ...,
        description="False when any page was not read or any attendee list was omitted.",
    )
