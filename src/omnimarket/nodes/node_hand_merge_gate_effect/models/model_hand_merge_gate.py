# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the merged-tree gate asked before a hand merge."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelHandMergeGateRequest(BaseModel):
    """One pull request at one head, and where its clone and its merged-tree check are."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    head_sha: str | None = None
    clone_path: str | None = None
    check_path: str | None = None


class ModelHandMergeGateResult(BaseModel):
    """The gate's answer; merge_sent is always False."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str
    head_sha: str
    gate_passes: bool
    reason: str
    detail: str
    shared: tuple[str, ...] = ()
    tests_required: tuple[str, ...] = ()
    base_head: str | None = None
    merge_sent: bool = False


__all__ = ["ModelHandMergeGateRequest", "ModelHandMergeGateResult"]
