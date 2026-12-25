# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the goal-scope rule answered for one pull request (OMN-20866)."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingGoalVerdict(StrEnum):
    """One pull request is in the goal, or the rule keeps it out."""

    ADMITTED = "admitted"
    HELD = "held"


__all__: list[str] = ["EnumPrLandingGoalVerdict"]
