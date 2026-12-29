# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumOverflowRead of the CI overflow decision."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumOverflowRead(StrEnum):
    """How far the reading of the waiting runs got."""

    COMPLETE = "complete"
    CUT = "cut"
    FAILED = "failed"


__all__ = ["EnumOverflowRead"]
