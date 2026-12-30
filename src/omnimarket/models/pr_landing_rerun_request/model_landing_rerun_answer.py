# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed answer to a rerun request: the verdict, who asked and why (OMN-23830)."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.landing_decision import PR_KEY_PATTERN, SHA_PATTERN
from omnimarket.models.pr_landing_rerun_request.enum_rerun_verdict import (
    EnumRerunVerdict,
)


class ModelLandingRerunAnswer(BaseModel):
    """The one answer to one request. It records the requester and the reason, as the ticket promises."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    pr: str = Field(pattern=PR_KEY_PATTERN)
    head_sha: str = Field(pattern=SHA_PATTERN, description="The head requested.")
    job: str = Field(min_length=1)
    requester: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    verdict: EnumRerunVerdict
    reruns_on_head: int = Field(
        ge=0,
        description="Re-runs already granted for this head, this answer's included.",
    )
    limit: int = Field(ge=0, description="The per-head limit read from the overlay.")
    current_head_sha: str | None = Field(
        default=None,
        pattern=SHA_PATTERN,
        description="head_moved: the head the tick reads now.",
    )
    would_rerun: bool = Field(
        default=False,
        description="Observe and replay mode: the verdict is rerun and no write was sent.",
    )
    written: bool = Field(
        default=False,
        description="Act mode: the re-run went out through the GitHub landing effect's writer.",
    )
    detail: str = ""

    @model_validator(mode="after")
    def _head_moved_names_the_head(self) -> ModelLandingRerunAnswer:
        """head_moved says which head the tick read; with none it read no head at all."""
        if (
            self.verdict is EnumRerunVerdict.HEAD_MOVED
            and self.current_head_sha is None
        ):
            raise ValueError("head_moved requires current_head_sha")
        return self


__all__: list[str] = ["ModelLandingRerunAnswer"]
