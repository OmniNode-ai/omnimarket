# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verdict one verification run gives one acceptance criterion (OMN-28271)."""

from __future__ import annotations

from enum import StrEnum


class EnumDodCriterionVerdict(StrEnum):
    """Verified and failed come from a bound check; everything else is unproven."""

    VERIFIED = "verified"
    FAILED = "failed"
    UNPROVEN = "unproven"


__all__ = ["EnumDodCriterionVerdict"]
