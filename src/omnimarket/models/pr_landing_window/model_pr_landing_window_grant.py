# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One grant: written by a person's or Main Chat's lane, never by the lander."""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.models.pr_landing_window.model_pr_landing_window_admission import (
    ModelPrLandingWindowAdmission,
)


class ModelPrLandingWindowGrant(BaseModel):
    """Leave to merge one named change once, with the facts it was issued on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    grant_id: str = Field(min_length=1)
    window_number: int = Field(gt=0)
    repository: str
    pr_number: int = Field(gt=0)
    pr_node_id: str = Field(min_length=1)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    base_ref: str = Field(min_length=1)
    base_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    ticket: str = Field(min_length=1)
    dispatch_id: str = Field(min_length=1)
    method: Literal["SQUASH"]
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    issuer: str = Field(min_length=1)
    admission: ModelPrLandingWindowAdmission
    admission_digest: str

    @staticmethod
    def digest_of(admission: ModelPrLandingWindowAdmission) -> str:
        """The digest the issuer stores beside the snapshot."""
        return hashlib.sha256(admission.model_dump_json().encode()).hexdigest()
