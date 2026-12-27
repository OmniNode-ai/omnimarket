# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One criterion's result on ``dod-verify-completed`` (OMN-28271).

Shared, because the verifier produces it and the verdict projection reads it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_dod_criterion_verdict import EnumDodCriterionVerdict


class ModelDodCriterionResult(BaseModel):
    """The verdict on one declared criterion, and the check that gave it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    criterion_label: str = Field(..., min_length=1, description="For example AC1.")
    verdict: EnumDodCriterionVerdict = Field(...)
    evidence_id: str | None = Field(
        default=None,
        description="Evidence id of the deciding check; None when no check answers.",
    )


__all__ = ["ModelDodCriterionResult"]
