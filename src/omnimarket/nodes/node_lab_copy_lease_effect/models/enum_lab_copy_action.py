# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one pass decided for one lab test copy."""

from __future__ import annotations

from enum import StrEnum


class EnumLabCopyAction(StrEnum):
    """Every value but SCALE_TO_ZERO, RESTORE and RENEWED leaves the copy as it is."""

    UNLEASED = "unleased"
    LEASE_LIVE = "lease_live"
    HELD = "held"
    HOLD_UNREADABLE = "hold_unreadable"
    IN_USE = "in_use"
    USE_UNREADABLE = "use_unreadable"
    VOLUME_UNPINNED = "volume_unpinned"
    ALREADY_OFF = "already_off"
    SCALE_TO_ZERO = "scale_to_zero"
    RESTORE = "restore"
    RENEWED = "renewed"
    WRITE_FAILED = "write_failed"
