# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One hosted test command and what the hand-over check decided about it (OMN-28795)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumHostedCommandState(StrEnum):
    RAN = "ran"
    OWED = "owed"
    NOT_FOR_CHANGE = "not-for-change"


class ModelRsdRanTests(BaseModel):
    """One finished pytest run of this check, in which no test was deselected."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head: str = Field(min_length=1, description="The commit the run read.")
    selectors: tuple[str, ...] = Field(
        description="The files or single tests the run was given."
    )


class ModelRsdHostedCommand(BaseModel):
    """A test command of a hosted job, or a workflow that could not be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow: str
    job: str = ""
    command: str = Field(
        default="", description="Empty when the workflow itself could not be read."
    )
    state: EnumHostedCommandState
    why: str = ""
