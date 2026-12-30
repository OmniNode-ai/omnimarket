# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reasons a terminal ledger row could not close a claim."""

from __future__ import annotations

from enum import StrEnum


class EnumClosingRefusal(StrEnum):
    """Why a closing row closed no start. A refused row gives no minutes, closure, pull request, check or block."""

    BLANK_NAME = "blank-name"
    TWO_NAMES = "two-names"
    UNKNOWN_CLAIM = "unknown-claim"
    NOT_OBSERVED = "not-observed"  # the named start is before the history read
    FUTURE_CLAIM = "future-claim"
    WRONG_TICKET = "wrong-ticket"
    RUN_MISMATCH = "run-mismatch"
    AMBIGUOUS_CLAIM = "ambiguous-claim"
    ALREADY_CLOSED = "already-closed"
    NO_TICKET = "no-ticket"
    NO_OPEN_CLAIM = "no-open-claim"


__all__ = ["EnumClosingRefusal"]
