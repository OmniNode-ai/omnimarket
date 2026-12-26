# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second lane's verdict on one binding of a pull request at one head (OMN-20497)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_landing_review import SHA_PATTERN

BINDING_PATTERN = r"^AC\d+$"


class EnumBindingVerdict(StrEnum):
    """What a recorded verdict says of one binding at one head."""

    ACCEPTED = "accepted"
    REFUSED = "refused"


class ModelLandingBindingVerdictRow(BaseModel):
    """One binding verdict a ledger row recorded for one head, at the time it was given."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_sha: str = Field(..., pattern=SHA_PATTERN)
    binding: str = Field(..., pattern=BINDING_PATTERN)
    verdict: EnumBindingVerdict
    at: datetime


__all__ = [
    "BINDING_PATTERN",
    "EnumBindingVerdict",
    "ModelLandingBindingVerdictRow",
]
