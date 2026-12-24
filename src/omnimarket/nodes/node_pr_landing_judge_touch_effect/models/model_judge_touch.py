# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the landing pass's judge touch (OMN-20768, OMN-27688)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelJudgePath(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    kind: str


class ModelJudgeTouchObservation(BaseModel):
    """What the reader saw of a worker's own change to what judges the PR."""

    model_config = ConfigDict(frozen=True)

    status: Literal["touched", "clean", "unreadable"]
    paths: list[ModelJudgePath] = Field(default_factory=list)
    detail: str = ""


class ModelWorkerLease(BaseModel):
    model_config = ConfigDict(frozen=True)

    lease_id: int
    pr: str  # the node's ``owner/repo#n`` or the watcher's ``repo#n``
    dispatch_head: str = ""
    is_cause: bool = False  # a shared-cause lease, never a per-PR one


class ModelWorkerResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    lease_id: int
    head_sha: str = ""


class ModelJudgeTouchRecord(BaseModel):
    """One PR's observation as the landing state keeps it (``judge_touches``)."""

    head: str = ""
    dispatch_head: str = ""
    lease_id: int = 0
    paths: list[ModelJudgePath] = Field(default_factory=list)
    status: str = ""
    detail: str = ""
    at: str = ""
    friction: bool = False
    disarm_event: bool = False


class ModelJudgeTouchRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    leases: list[ModelWorkerLease]
    results: list[ModelWorkerResult]
    prior_touches: dict[str, ModelJudgeTouchRecord] = Field(default_factory=dict)
    live_state: dict[str, str] = Field(
        default_factory=dict
    )  # PR short key to OPEN, MERGED or CLOSED
    live_base: dict[str, str] = Field(
        default_factory=dict
    )  # PR short key to its base branch
    default_branches: dict[str, str] = Field(default_factory=dict)
    landing_branch: str = "dev"
    now: str
    ledger_lane: str = "landing-controller"


class ModelJudgeTouchEvent(BaseModel):
    """One decisions row: ``judge_touch`` (touched, unreadable) or ``judge_friction`` (written, failed)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["judge_touch", "judge_friction"]
    subject: str
    outcome: str
    head_sha: str = ""
    lease_id: int | None = None
    paths: list[ModelJudgePath] = Field(default_factory=list)
    detail: str = ""
    read_error: str = ""


class ModelJudgeTouchResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    touches: dict[str, ModelJudgeTouchRecord]  # the next ``judge_touches`` state
    events: list[ModelJudgeTouchEvent]
