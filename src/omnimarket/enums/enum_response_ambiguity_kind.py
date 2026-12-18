# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a located response is refused in the first parse (OMN-27778)."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumResponseAmbiguityKind(StrEnum):
    """The two ambiguities a graded span can carry."""

    NESTED_ALTERNATIVE = "nested_alternative"
    DUPLICATE_KEY = "duplicate_key"
