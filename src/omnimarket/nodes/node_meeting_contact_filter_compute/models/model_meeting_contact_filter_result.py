# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Result of the meeting contact filter."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.models.meeting_contacts.model_meeting_contact_candidate import (
    ModelMeetingContactCandidate,
)


class ModelMeetingContactFilterResult(BaseModel):
    """``not_read`` is never the same answer as an empty list of candidates."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["read", "not_read"]
    candidates: tuple[ModelMeetingContactCandidate, ...] = ()
