# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the lane-carrying lab bus (OMN-28708)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLabLaneBusRequest(BaseModel):
    """The lane an opened bus was resolved for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str | None


class ModelLabLaneBusResult(BaseModel):
    """The lane the carried bus reports."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str | None
