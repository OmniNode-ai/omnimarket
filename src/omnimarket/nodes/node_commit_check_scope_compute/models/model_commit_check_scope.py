# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of node_commit_check_scope_compute."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelCommitCheckScopeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    merge_parent: str | None
    staged: list[str]
    differs_from_merge_parent: list[str]
    changed: list[str]
    untracked: list[str]


class ModelCommitCheckScopeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: list[str]
    reason: Literal["merge", "staged", "working_tree", "nothing"]
