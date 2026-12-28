# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumOverflowSignal of the CI overflow decision."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumOverflowSignal(StrEnum):
    """What one reading says."""

    OVER = "over"
    FREE = "free"
    UNKNOWN = "unknown"


__all__ = ["EnumOverflowSignal"]
