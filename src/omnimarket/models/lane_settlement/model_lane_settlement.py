# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lab hosts report of their lanes' runs, and what the fill makes of it (OMN-26673)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "ModelHostRuns",
    "ModelLaneEnding",
    "ModelLaneHost",
    "ModelLaneHosts",
    "ModelLaneRunsSettings",
    "ModelLaneSettlement",
    "ModelLaneSettlementBounds",
    "ModelLaneSettlementRequest",
    "ModelOpenClaim",
    "ModelRunEvidence",
]


class ModelOpenClaim(BaseModel):
    """A remote lane's newest CLAIM with no TERMINAL after it: where its run is, so the host can be asked about it."""

    model_config = _FROZEN

    lane: str
    at: datetime
    host: str
    run: str
    ticket: str
    #: The CLAIM's ``pr=`` cell as written, else empty.
    pr: str = ""


class ModelRunEvidence(BaseModel):
    """What a host holds of one run that has no live process. ``outcome`` is the lane's own word, empty when it gave none."""

    model_config = _FROZEN

    run: str
    #: The engine was started: the run left a process id or a transcript.
    started: bool = False
    outcome: str = ""
    ended_at: datetime | None = None
    exit_code: int | None = None
    #: The signal that ended it, from the guard's end line or an exit code over 128.
    signal: str = ""
    delegation: str = ""
    #: The one pull request the lane opened (``repo#n``), else empty.
    pr: str = ""
    note: str = ""
    #: The lane's own worktree, relative to the registry root, its branch, and whether origin holds the branch's head.
    worktree: str = ""
    branch: str = ""
    pushed: bool = False


class ModelHostRuns(BaseModel):
    """One host's answer. ``unread`` says why it gave none; its lanes are then neither counted out nor closed."""

    model_config = _FROZEN

    host: str
    live: tuple[str, ...] = ()
    evidence: tuple[ModelRunEvidence, ...] = ()
    unread: str = ""


class ModelLaneHost(BaseModel):
    """A lab host the pass asks: its name in CLAIM rows and its destinations, tried in order."""

    model_config = _FROZEN

    name: str
    targets: tuple[str, ...] = Field(min_length=1)


class ModelLaneHosts(BaseModel):
    """The hosts that can hold a lane, and the registry roots whose worktrees a lane may leave."""

    model_config = _FROZEN

    hosts: tuple[ModelLaneHost, ...]
    roots: tuple[str, ...] = ()


class ModelLaneSettlementBounds(BaseModel):
    """The waits and the read bounds of one pass."""

    model_config = _FROZEN

    #: A CLAIM this young with no process is a lane still starting.
    start_grace_s: int = Field(ge=1)
    #: A run that ended this recently is left to its own runner, which writes the TERMINAL.
    end_grace_s: int = Field(ge=1)
    read_timeout_s: int = Field(ge=1)
    connect_timeout_s: int = Field(ge=1)
    #: One git read of a lane's worktree on its host.
    git_timeout_s: int = Field(ge=1)
    #: Endings appended at once: each append is its own process.
    max_parallel_writes: int = Field(ge=1)


class ModelLaneRunsSettings(BaseModel):
    """The contract's ``lane_runs`` section: where a host keeps its runs, and the bounds of reading them."""

    model_config = _FROZEN

    runs_dir: str
    transcripts_dir: str
    bounds: ModelLaneSettlementBounds


class ModelLaneSettlementRequest(BaseModel):
    model_config = _FROZEN

    claims: tuple[ModelOpenClaim, ...]
    hosts: tuple[ModelHostRuns, ...]
    now: datetime
    bounds: ModelLaneSettlementBounds


class ModelLaneEnding(BaseModel):
    """The TERMINAL row of a lane that ended and whose runner is gone."""

    model_config = _FROZEN

    lane: str
    run: str
    outcome: str
    row: str


class ModelLaneSettlement(BaseModel):
    model_config = _FROZEN

    #: Live processes the hosts report.
    live: int = Field(ge=0)
    #: What holds room: the live runs, the lanes still starting, and the lanes of a host that did not answer.
    running: frozenset[str]
    unread: tuple[str, ...] = ()
    endings: tuple[ModelLaneEnding, ...] = ()
