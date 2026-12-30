# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the landing worker lease effect, spawn half (OMN-27680)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelStartRecord(BaseModel):
    """What the detached start reports: the worker's pid, or why it did not start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pid: int | None = None
    spawn_error: str = ""


class ModelWorkerLeaseRequest(BaseModel):
    """One post-decision action the landing pass performs: a worker start or a companion rebuild request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["dispatch_worker", "companion_rebuild"]
    tick: int
    subject: str
    head_sha: str
    lease_id: int = 0
    brief: dict[str, Any] = Field(default_factory=dict)
    short: str = ""
    head_ref: str = ""
    worker_input: str = ""
    pr_title: str = ""
    ladder_index: int = 0
    open_check_fixes: list[str] = Field(default_factory=list)
    absent_required: list[str] = Field(default_factory=list)
    known_check_fixes: list[str] = Field(default_factory=list)
    avoid_hosts: list[str] = Field(default_factory=list)
    live_head: str = Field(
        default="", description="The head GitHub has now; empty for a cause group"
    )
    claim_refused_why: str = Field(
        default="",
        description="Why a cause lane's CLAIM was not written; non-empty refuses",
    )
    defer_reason: str = Field(
        default="", description="Non-empty defers the start to the next tick"
    )
    rebuild_key: str = ""
    cloned_repos: list[str] | None = Field(
        default=None,
        description="Repository names, without owner, that the worker's target holds a clone of; None when not read",
    )


class ModelWorkerLeaseRow(BaseModel):
    """The decision-log row of the action: kind and outcome match the landing controller's row of the same tick."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    subject: str
    head_sha: str
    lease_id: int | None
    outcome: str
    detail: str


class ModelWorkerLeaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row: ModelWorkerLeaseRow
