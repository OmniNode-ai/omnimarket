# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The question whether a listed folder may answer git reads, and its answer (OMN-28773)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelOwnCheckoutRequest(BaseModel):
    """A folder and, when a branch is asked about, origin's branch it must hold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clone: Path
    branch: str | None = None


class ModelOwnCheckoutAnswer(BaseModel):
    """Whether the folder may be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    readable: bool
