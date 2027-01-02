# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The upstream change a pull request's last fix worker ended ``upstream_open`` on (OMN-26208)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingUpstreamHold(BaseModel):
    """One upstream change, with the head it had when the worker's result was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(..., min_length=1, description="The upstream change, repo#n.")
    head_sha: str = Field(
        ..., pattern=r"^[0-9a-f]{40}$", description="The head it had then."
    )
