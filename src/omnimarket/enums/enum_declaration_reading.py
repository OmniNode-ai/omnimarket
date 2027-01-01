# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three readings of one report line."""

from __future__ import annotations

from enum import StrEnum


class EnumDeclarationReading(StrEnum):
    """One closed set of the protocol."""

    NONE = "none"
    MALFORMED = "malformed"
    DECLARED = "declared"
