# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumOverflowMode of the CI overflow decision."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumOverflowMode(StrEnum):
    """The stored switch of the overflow."""

    OFF = "off"
    SHADOW = "shadow"
    ON = "on"


__all__ = ["EnumOverflowMode"]
