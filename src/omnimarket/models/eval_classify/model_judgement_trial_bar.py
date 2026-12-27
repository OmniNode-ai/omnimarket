# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bar a judgement trial is read against: the settings record ``judgement_trial_bar``.

Every key is required and nothing here has a default, so a record that lacks a key is refused.
The settings store holds the only values.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelJudgementTrialBar(BaseModel):
    """The limits of one arm; the three shares are fractions from 0 to 1."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    max_wrong_accept_upper_bound: float = Field(
        ge=0,
        le=1,
        description="Share: upper end of the 95 percent interval of wrong rows accepted.",
    )
    max_refused_pairs_accepted: int = Field(
        ge=0, description="Count: wrong rows of kind natural that an arm may accept."
    )
    max_right_not_accepted: float = Field(
        ge=0, le=1, description="Share of the right rows an arm did not accept."
    )
    max_no_vote_share: float = Field(
        ge=0,
        le=1,
        description="Share of rows without a vote; above it the arm has no result.",
    )


__all__ = ["ModelJudgementTrialBar"]
