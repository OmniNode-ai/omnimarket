# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumOverflowPhase of the CI overflow reducer."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumOverflowPhase(StrEnum):
    """Where one question stands."""

    ASKED = "asked"
    STAYED = "stayed"
    RESERVED = "reserved"
    STARTED = "started"
    RUNNING = "running"
    ENDED = "ended"
    ACCEPTED = "accepted"
    GAVE_UP = "gave_up"


__all__ = ["EnumOverflowPhase"]
