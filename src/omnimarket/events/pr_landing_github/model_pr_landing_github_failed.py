# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Failure event of node_pr_landing_github_effect (OMN-19826, contract 1.1.0 by OMN-19831).

Contract 1.1.0 adds ``pr_state``: an arm or enqueue refused after its own read
(draft, held, not open, head moved, or the live merge policy) carries the PR
state that read saw, so the orchestrator can turn it into a snapshot. It also
lets ``head_sha`` be None on a read_pr_state asked without one.
"""

from __future__ import annotations

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.events.pr_landing.enum_pr_landing_withheld_reason import (
    EnumPrLandingWithheldReason,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_failure_reason import (
    EnumPrLandingGithubFailureReason,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_mode import (
    EnumPrLandingGithubMode,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.events.pr_landing_github.model_github_pr_state_fact import (
    ModelGithubPrStateFact,
)
from omnimarket.events.pr_landing_github.model_github_quota_reading import (
    ModelGithubQuotaReading,
)
from omnimarket.models.pr_landing_github_failure_reason_rules import (
    check_failure_reason_rules,
)


class ModelPrLandingGithubFailed(BaseModel):
    """An operation did not complete, with a typed reason.

    Every failure carries a header quota reading except ``transport_error``,
    where no response arrived. A ``quota_floor`` refusal made no call, so it has
    no HTTP status and carries the reading that triggered it. dry_run calls
    nothing and so never fails against GitHub.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    operation: EnumPrLandingGithubOperation
    mode: EnumPrLandingGithubMode
    repository: str
    pr_number: int = Field(gt=0)
    head_sha: str | None = Field(default=None, min_length=40, max_length=40)
    reason: EnumPrLandingGithubFailureReason
    detail: str = Field(min_length=1)
    http_status: int | None
    retry_after_seconds: int | None = Field(default=None, ge=0)
    pr_state: ModelGithubPrStateFact | None = None
    quota: ModelGithubQuotaReading | None

    @model_validator(mode="after")
    def _reason_rules(self) -> Self:
        check_failure_reason_rules(self)
        if self.reason is EnumPrLandingGithubFailureReason.GATE_WITHHELD:
            # A consumer may return to polling only when the policy read
            # matches the command and the effect withheld the mutation.
            if (
                self.pr_state is None
                or self.pr_state.pr_number != self.pr_number
                or self.pr_state.head_sha != self.head_sha
            ):
                raise ValueError(
                    "gate_withheld needs the policy read for this PR and head"
                )
            EnumPrLandingWithheldReason(self.detail)
        return self
