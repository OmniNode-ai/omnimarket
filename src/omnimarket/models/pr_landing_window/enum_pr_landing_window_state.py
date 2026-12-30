# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The state of the one-target landing window row."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingWindowState(StrEnum):
    """The state of the one-target landing window row."""

    CLOSED = "closed"
    OPEN = "open"
    CONSUMED = "consumed"
    MAY_BE_SENT = "may_be_sent"
    UNSENT = "unsent"
    RECONCILED = "reconciled"
    UNCERTAIN = "uncertain"
