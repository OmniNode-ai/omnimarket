# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a verification run stored no criterion row (OMN-28271)."""

from __future__ import annotations

from enum import StrEnum


class EnumDodCriterionRefusal(StrEnum):
    """Typed reason reported when criterion rows are refused."""

    NO_CRITERION_RESULTS = "no_criterion_results"


__all__ = ["EnumDodCriterionRefusal"]
