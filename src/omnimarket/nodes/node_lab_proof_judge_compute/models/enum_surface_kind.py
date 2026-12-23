# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumSurfaceKind: where the lab can see a node run."""

from __future__ import annotations

from enum import StrEnum


class EnumSurfaceKind(StrEnum):
    """What a node's contract says about where it runs."""

    LOCAL = "local"
    CONSUMED = "consumed"
    DECLARED = "declared"
    UNDETERMINED = "undetermined"
    UNCALLED = "uncalled"
