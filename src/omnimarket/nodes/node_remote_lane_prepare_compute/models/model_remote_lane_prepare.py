# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed facts and verdict of a remote lane's prepare step (OMN-21414)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelPrepareClone(BaseModel):
    """What the runner read of one plugin clone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    core_bare: bool
    dot_git_is_dir: bool
    toplevel_resolves: bool


class ModelRemoteLanePrepareRequest(BaseModel):
    """Facts the runner already reads; ``None`` means the fact was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_state: Literal["open", "merged", "closed", "unknown"] = "unknown"
    pull_head_branches: int | None = None
    clones: tuple[ModelPrepareClone, ...] = ()
    probe_sha: str | None = None
    probe_sha_on_remote_branch: bool | None = None
    merge_base_with_default: str | None = None


class ModelCloneRead(BaseModel):
    """How one clone is to be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    mode: Literal["working-tree", "bare", "normal"]


class ModelRemoteLanePrepareVerdict(BaseModel):
    """The typed verdict: terminal and retryable are told apart, never one exit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_verdict: Literal["proceed", "pr-closed"]
    terminal: bool
    close_queue_line: bool
    retryable: bool
    reasons: tuple[str, ...] = ()
    clone_reads: tuple[ModelCloneRead, ...] = ()
    probe_ref: str | None = None
    probe_ref_source: Literal["sha", "merge-base", "none"] = "none"


__all__: list[str] = [
    "ModelCloneRead",
    "ModelPrepareClone",
    "ModelRemoteLanePrepareRequest",
    "ModelRemoteLanePrepareVerdict",
]
