# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a folder of an ended lane is."""

from __future__ import annotations

from enum import StrEnum


class EnumLaneFolderKind(StrEnum):
    """A linked work tree, a standalone clone, a folder that is no tree, or a folder that is not there."""

    LINKED_TREE = "linked-tree"
    STANDALONE_CLONE = "standalone-clone"
    NO_TREE = "no-tree"
    MISSING = "missing"
