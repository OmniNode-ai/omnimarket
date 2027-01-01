# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One run of the workflow: the named check, its test and the two delegation routes."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelRedCheckRepairRequest(BaseModel):
    """One named red required check on one draft."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    ticket: str = Field(..., pattern=r"^OMN-[0-9]+$")
    caller_lane: str = Field(..., min_length=1)
    check_name: str = Field(..., min_length=1)
    worktree: str = Field(..., min_length=1, description="The draft's worktree.")
    branch: str = Field(..., min_length=1, description="The draft's head branch.")
    test_argv: tuple[str, ...] = Field(..., min_length=1, description="The named test.")
    lab_backend_id: str = Field(..., min_length=1, description="Route of lab tries.")
    sonnet_backend_id: str = Field(
        ..., min_length=1, description="Route of the Sonnet try through delegation."
    )
    state_root: str = Field(..., min_length=1, description="Private receipt folder.")
