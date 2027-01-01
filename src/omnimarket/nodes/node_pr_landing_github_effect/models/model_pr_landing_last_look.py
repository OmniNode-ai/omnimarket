# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_pr_landing_github_effect."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLastLookFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admission_refusal: str | None
    first_base: str
    second_base: str | None
    first_version: int
    mark_version: int
    second_version: int | None
    final_version: int | None
    send_identity: str
    quota_identity: str | None
    quota_resource: str | None
    quota_remaining: int | None
    quota_reset: int | None
    quota_floor: int | None
    quota_checked_at: float
    window_refusal: str | None
    grant_expires_at: float
    finished_at: float


class ModelPrLandingLastLookRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: ModelLastLookFacts


class ModelPrLandingLastLookResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refusal: str | None
