# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who set the answer limit that counted for one call (OMN-28664)."""

from __future__ import annotations

from enum import StrEnum


class EnumAnswerLimitSource(StrEnum):
    """``not_applied``: the caller gave a limit that the route does not carry."""

    CALLER = "caller"
    BACKEND = "backend"
    NOT_APPLIED = "not_applied"


__all__ = ["EnumAnswerLimitSource"]
