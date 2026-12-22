# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The newest build a namespace was rolled to and passed its check on (OMN-28156)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelProvenBuild(BaseModel):
    """The build tag, the namespace that ran it and when its check passed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    tag: str = Field(min_length=1)
    proven_at: datetime


__all__: list[str] = ["ModelProvenBuild"]
