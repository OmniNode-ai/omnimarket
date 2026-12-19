# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models and ports of node_lane_verdict_close_effect (OMN-27913)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class ModelLaneVerdictCloseCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    since: datetime
    now: datetime
    lane: str = Field(min_length=1)
    write: bool = True


class ModelPrLive(BaseModel):
    """One live read of a pull request: its state, head and net diff counts (None when the diff is unreadable)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: str
    head: str
    additions: int | None = None
    deletions: int | None = None
    changed_files: int | None = None


class ModelVerdictRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    pr: str
    head: str
    superseded_by: str
    verdict: Literal[
        "close", "refuse", "already_closed", "already_judged", "unreadable"
    ]
    reason: str = ""


class ModelLaneVerdictCloseResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    status: Literal["completed", "failed"]
    records: tuple[ModelVerdictRecord, ...] = ()
    rows: tuple[str, ...] = Field(default=(), description="STATUS rows written")
    error: str = ""


@runtime_checkable
class ProtocolPrLiveRead(Protocol):
    """Read a pull request live; None when it cannot be read."""

    def read(self, key: str) -> ModelPrLive | None: ...


@runtime_checkable
class ProtocolPrWrites(Protocol):
    """The three writes of a close: the PR claim, the verdict comment and the close."""

    def claim(self, key: str) -> None: ...

    def comment(self, key: str, body: str) -> None: ...

    def close(self, key: str) -> None: ...
