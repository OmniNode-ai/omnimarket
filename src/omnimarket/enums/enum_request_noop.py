# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a delivery that wrote no row did so by design."""

from __future__ import annotations

from enum import StrEnum


class EnumRequestNoop(StrEnum):
    """One closed set of the protocol."""

    ATTEST_SKIPPED = "attest_skipped"
    SAY_NOTHING = "say_nothing"
