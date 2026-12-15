# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one landing state mirror pull (OMN-27594)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingStateMirrorRequest(BaseModel):
    """What one pull needs: the lab copy, the readers' directory, and whether a Mac controller is loaded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str = Field(
        min_length=1, description="'<ssh host>:<directory>' of the lab copy."
    )
    destination: str = Field(
        min_length=1, description="The directory the Mac readers read."
    )
    controller_loaded: bool = Field(
        description="A Mac landing controller agent is loaded."
    )


class ModelLandingStateMirrorResult(BaseModel):
    """What one pull did."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    reason: str = ""
    lab_tick: int | None = None
    files: dict[str, str] = Field(default_factory=dict)
