# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where a frozen repository's new work goes: the one rule the lab fill's send gate and the lane queue's door both read."""

from __future__ import annotations

from collections.abc import Mapping


def frozen_destination(
    brief: str, repo: str, frozen_repos: Mapping[str, str]
) -> str | None:
    """The destination of a frozen repo's new work, or None when the repo is not frozen or the brief continues a PR or is patch-only."""
    short = repo.split("/")[-1]
    if not short or short not in frozen_repos:
        return None
    if "continues-pr=" in brief or "patch-only=" in brief:
        return None
    return frozen_repos[short]
