# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed answer when update-branch is not sent (OMN-20866).

An update moves the head and voids its lab proof, so a draft, a closed or a
held pull request gets no write. The refusal is an answer, not a failure: the
command is not retried.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumUpdateBranchRefusal(StrEnum):
    """Why update-branch was not sent."""

    DRAFT = "draft"
    CLOSED = "closed"
    HOLD_IN_FORCE = "hold_in_force"
    HOLDS_UNKNOWN = "holds_unknown"


class ModelUpdateBranchRefusal(BaseModel):
    """One refused update-branch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumUpdateBranchRefusal = Field(..., description="Which check refused.")
    repo: str = Field(..., description="GitHub repo slug.")
    pr_number: int = Field(..., description="Pull request number.")
    detail: str = Field(default="", description="What the check read.")
    hold_ids: tuple[str, ...] = Field(
        default=(), description="The HOLD rows in force, for hold_in_force."
    )

    def __str__(self) -> str:
        text = (
            f"update-branch refused on {self.repo}#{self.pr_number}: "
            f"{self.reason.value}"
        )
        return f"{text}: {self.detail}" if self.detail else text


__all__: list[str] = ["EnumUpdateBranchRefusal", "ModelUpdateBranchRefusal"]
