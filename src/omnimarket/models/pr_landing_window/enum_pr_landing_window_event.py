# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What can happen to the window row."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingWindowEvent(StrEnum):
    """What can happen to the window row."""

    OPEN = "open"
    CONSUME = "consume"
    REFUSE = "refuse"
    WITHHOLD = "withhold"
    MARK = "mark"
    ANSWER_MERGED = "answer_merged"
    ANSWER_UNKNOWN = "answer_unknown"
    RECOVER = "recover"
    CLOSE = "close"
    OBSERVED_MERGE = "observed_merge"
