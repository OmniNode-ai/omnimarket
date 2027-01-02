# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One grant: a part of the ``landing_window`` document, written by a person's or Main Chat's lane, never by the lander."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelPrLandingWindowGrant(BaseModel):
    """Leave to merge one named change once. It says which change; the gates say whether now."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    window_number: int = Field(gt=0)
    repository: str
    pr_number: int = Field(gt=0)
    pr_node_id: str = Field(min_length=1)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    base_ref: str = Field(min_length=1)
    ticket: str = Field(min_length=1)
    method: Literal["SQUASH"]
    # A stored document carries the time as text.
    expires_at: AwareDatetime = Field(strict=False)
    # For audit, not proof: the name is what the writer says.
    issuer: str = Field(min_length=1)
    reason: str = Field(min_length=1)
