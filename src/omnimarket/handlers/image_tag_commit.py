# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The source commit a build tag names, shared by the rollout node's readers and the sprint closer (OMN-28273)."""

from __future__ import annotations

import re

_TAG_COMMIT = re.compile(r"(?:^|-)([0-9a-f]{7,40})$")


def commit_of_tag(tag: str) -> str | None:
    """The commit at the end of a build tag; an all-digit run is a date or a number, not a commit."""
    found = _TAG_COMMIT.search(tag)
    if found is None or found.group(1).isdigit():
        return None
    return found.group(1)


__all__ = ["commit_of_tag"]
