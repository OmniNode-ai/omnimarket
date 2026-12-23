# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a contract heal and its git side share: a conflicting file, its merge and the killed-hooks refusal (OMN-27684)."""

from __future__ import annotations

from dataclasses import dataclass

# the refusal of a commit killed past its time limit: the repository's hooks failed the heal
HOOKS_KILLED = "the commit's hooks ran past"


@dataclass(frozen=True)
class ConflictedFile:
    """One file git reports conflicting between the PR head and its base: its three sides."""

    path: str
    base_text: str
    head_text: str
    base_branch_text: str


@dataclass(frozen=True)
class ContractMerge:
    """One contract's three-way merge: the merged text, or ``None`` with why it was refused."""

    merged_text: str | None
    refusal: str = ""
