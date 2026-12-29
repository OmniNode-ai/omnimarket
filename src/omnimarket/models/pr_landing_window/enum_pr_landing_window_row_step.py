# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lander does with the window row for the number a grant names."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingWindowRowStep(StrEnum):
    """What the lander does with the window row for the number a grant names."""

    OPEN = "open"
    KEEP = "keep"
    RETIRE = "retire"
    REPLACE = "replace"
