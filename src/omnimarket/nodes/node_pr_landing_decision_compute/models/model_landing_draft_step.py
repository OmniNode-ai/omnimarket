# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A draft's whole test run as read, and the one next step the decision plans for it (OMN-27838)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingDraftStep,
    EnumLandingWholeTestsState,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    PR_KEY_PATTERN,
    SHA_PATTERN,
)


class ModelLandingWholeTestsFact(BaseModel):
    """The newest whole test run the collector read for the PR; ``not_run`` says it read none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_sha: str = Field(..., pattern=SHA_PATTERN)
    state: EnumLandingWholeTestsState


class ModelLandingDraftStep(BaseModel):
    """One step owed by one draft at one head, planned for the node that performs it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    head_sha: str = Field(..., pattern=SHA_PATTERN)
    step: EnumLandingDraftStep
    base_conflict: bool = Field(
        default=False,
        exclude_if=lambda value: not value,
        description="The head conflicts with its base: the join is a merge the heal node makes, not a branch update.",
    )


__all__ = ["ModelLandingDraftStep", "ModelLandingWholeTestsFact"]
