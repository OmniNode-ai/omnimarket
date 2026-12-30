# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The project a delegated model may read (OMN-28191).

Shared: the Claude Code prompt hook hands the project over, the file tools ask for it, and
``node_open_project_effect`` answers both.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelOpenProjectRequest(BaseModel):
    """Which project to hand to the programs this process starts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hand_over: bool = Field(
        default=False, description="Drop any handed folder, then hand over this one."
    )
    folder: object = Field(
        default=None,
        description="As the hook event says it; what is no usable text counts as none.",
    )


class ModelOpenProjectResult(BaseModel):
    """The folder that may be read, or none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root: Path | None = None
