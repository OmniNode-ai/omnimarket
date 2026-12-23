# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The features-only request the red-check shadow node answers. No label field can exist on it."""

from pydantic import AwareDatetime, Field

from omnimarket.models.ci_red_shadow.model_ci_red_shadow_record import (
    ModelCiRedAttempt,
)

LOG_TAIL_MAX_CHARS = 6000


class ModelCiRedShadowRequest(ModelCiRedAttempt):
    """One failed check attempt as the controller saw it at the anchor tick."""

    base: str = Field(..., min_length=1)
    workflow: str = Field(..., min_length=1)
    conclusion: str = Field(..., min_length=1)
    failed_steps: tuple[str, ...] = ()
    error_lines: tuple[str, ...] = ()
    log_tail: str = Field(default="", max_length=LOG_TAIL_MAX_CHARS)
    excerpt_missing: str | None = Field(
        default=None, description="Why no log excerpt was available, when none was."
    )
    base_head_same_red: bool = False
    other_armed_prs_red: int = Field(default=0, ge=0)
    reruns_spent: int = Field(default=0, ge=0)
    behind_base: bool = False
    observed_at: AwareDatetime
