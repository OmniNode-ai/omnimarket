# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The remote-lane runner's exit codes and words that say a start did not happen (OMN-27720)."""

from __future__ import annotations

from enum import IntEnum, StrEnum


class EnumRunnerExit(IntEnum):
    """The runner's exit code."""

    #: No host took the line.
    NOT_PLACED = 75
    #: The host was chosen and no session ran.
    UNSTARTED = 76


class EnumRunnerWord(StrEnum):
    """What the runner prints."""

    #: The reason a line carries when no host took it.
    NOT_PLACED = "no-host"
    #: A host's lane guard turned the start away at its cap, or could not read the cap.
    GUARD_REFUSED = "LANE-GUARD-REFUSED "
    #: A fault of the runner's own host (a tool or a login it needs is missing): no line can place until it is fixed.
    PREREQUISITE_MISSING = "prerequisite-unavailable"
