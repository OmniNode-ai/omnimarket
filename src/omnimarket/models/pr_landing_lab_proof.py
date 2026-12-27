# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request for one head's lab proof and its result, on the bus.

The landing orchestrator asks, the lab prover node places the work, and its
result folds back onto the pull request's workflow row. Both messages name the
repository, the pull request and the full head.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

_HEAD = r"^[0-9a-f]{40}$"
_REPOSITORY = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"


PROOF_LANE = "pr-landing-lab-proof"
WORK_UNIT_PREFIX = "prlp"


class EnumPrLandingLabProofOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_RUN = "not_run"


class ModelPrLandingLabProofRequested(BaseModel):
    """One request for the lab proof of one head."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repository: str = Field(..., pattern=_REPOSITORY)
    pr_number: int = Field(..., ge=1)
    head_sha: str = Field(..., pattern=_HEAD)
    requested_at: datetime


class ModelPrLandingLabProofPlacementOverlay(BaseModel):
    """A deployment's declaration of where and how a head is proven."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_host: str = ""
    argv: tuple[str, ...] = ()


class ModelPrLandingLabProofResult(BaseModel):
    """What became of one requested proof."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repository: str = Field(..., pattern=_REPOSITORY)
    pr_number: int = Field(..., ge=1)
    head_sha: str = Field(..., pattern=_HEAD)
    outcome: EnumPrLandingLabProofOutcome
    host: str = ""
    log_path: str = ""
    detail: str = Field(default="", max_length=2000)


__all__: list[str] = [
    "PROOF_LANE",
    "WORK_UNIT_PREFIX",
    "EnumPrLandingLabProofOutcome",
    "ModelPrLandingLabProofPlacementOverlay",
    "ModelPrLandingLabProofRequested",
    "ModelPrLandingLabProofResult",
]
