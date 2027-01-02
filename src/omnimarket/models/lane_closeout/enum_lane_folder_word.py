# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one word the sweep decides for one folder of an ended lane."""

from __future__ import annotations

from enum import StrEnum


class EnumLaneFolderWord(StrEnum):
    """``remove`` nothing would be lost, ``save_first`` work is not saved yet, ``keep`` it must stay."""

    REMOVE = "remove"
    SAVE_FIRST = "save_first"
    KEEP = "keep"
