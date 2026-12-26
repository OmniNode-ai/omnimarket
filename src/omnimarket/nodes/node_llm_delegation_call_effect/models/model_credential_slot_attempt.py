# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""One credential slot tried inside a single delegation request (OMN-27099)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelCredentialSlotAttempt(BaseModel):
    """The slot number and outcome of one try; never the key value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slot: int = Field(..., ge=1, description="1-based position in the ordered list.")
    outcome: Literal["answered", "refused", "rate_limited", "absent", "failed"]
    http_status: int | None = None
    key_ref: str | None = Field(
        default=None, description="The store name of the key that was tried."
    )
