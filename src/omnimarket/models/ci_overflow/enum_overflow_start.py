# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumOverflowStart of the CI overflow reducer."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumOverflowStart(StrEnum):
    """What is known about one start request."""

    ACCEPTED = "accepted"
    REFUSED = "refused"
    UNKNOWN = "unknown"


__all__ = ["EnumOverflowStart"]
