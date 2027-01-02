# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What became of one folder of an ended lane."""

from __future__ import annotations

from enum import StrEnum


class EnumLaneFolderState(StrEnum):
    """``planned`` is written before a removal starts, so a folder is never gone without its entry."""

    PLANNED = "planned"
    REMOVED = "removed"
    PARTLY_REMOVED = "partly-removed"
    KEPT = "kept"
    ABSENT = "absent"
