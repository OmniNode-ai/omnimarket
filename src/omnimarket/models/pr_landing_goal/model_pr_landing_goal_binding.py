# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which goal judgment a landing command and its flight were made from (OMN-28612).

The binding is made once, by the dispatch that wins the row, and carried
unchanged by the command and by the flight that records it. It holds no row
version and no time.
"""

from __future__ import annotations

from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.pr_landing_goal.model_pr_landing_goal_judged import (
    ModelPrLandingGoalJudged,
)

# Fixed forever: stored bindings are compared with identities derived under it.
_JUDGMENT_NAMESPACE = UUID("9b7d2f0a-3c61-4a58-8f1e-6d0a5c2b7e94")


def judgment_identity(judged: ModelPrLandingGoalJudged) -> UUID:
    """The identity of one judgment, derived from everything it says.

    The producer's pass id alone does not name a judgment: a pass request that
    is delivered again judges again under the same id.
    """
    return uuid5(_JUDGMENT_NAMESPACE, judged.model_dump_json())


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

    def names(self, repository: str, pr_number: int, head_sha: str | None) -> bool:
        """Whether this binding's subject is that pull request at that head."""
        return (self.repository, self.pr_number, self.head_sha) == (
            repository,
            pr_number,
            head_sha,
        )


__all__: list[str] = ["ModelPrLandingGoalBinding", "judgment_identity"]
