# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which goal judgment a landing command and its flight were made from (OMN-28612).

The binding is made once, by the dispatch that wins the row, and carried
unchanged by the command and by the flight that records it. It holds no row
version and no time.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelPrLandingGoalBinding(BaseModel):
    """The winning dispatch's generation, the judgment's identity and its subject."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    generation: int = Field(
        ..., ge=1, strict=True, description="The number of the winning dispatch."
    )
    judgment_id: UUID = Field(..., description="Identity of the judgment used.")
    repository: str = Field(
        ..., pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", description="owner/name."
    )
    pr_number: int = Field(..., ge=1, strict=True)
    head_sha: str = Field(..., pattern=r"^[0-9a-f]{40}$", description="Full head.")


__all__: list[str] = ["ModelPrLandingGoalBinding"]
