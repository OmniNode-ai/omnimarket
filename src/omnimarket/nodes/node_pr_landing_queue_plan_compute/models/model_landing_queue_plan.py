# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merge queue moves one landing tick plans: a declared cause fix's jump and a red base's dequeues.

The per-PR reading (queue membership, base, head, rollup, the checks a base-branch red holds) and the declared
cause fixes with the checks each fixes are read before this node runs; the request carries them with the
memories the earlier ticks left, and the outcome of each move already performed. The result is the moves to
perform, the decision-log rows of the performed ones, and the next memories. State is the caller's, never a file.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelQueueLivePr(BaseModel):
    """One pull request's live read, as far as the queue moves need it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    short: str = Field(min_length=3, description="The watcher's key, repo#n.")
    head: str = ""
    state: str = "OPEN"
    queued: bool = False
    base: str = ""
    base_key: str = Field(default="", description="repo:base, the key of the gate.")
    queue_base: bool = Field(
        default=False, description="The base is a merge queue base."
    )
    rollup: str = ""
    base_block_checks: tuple[str, ...] = Field(
        default=(),
        description="The checks of an active base-branch red this PR reads, or none.",
    )

    @property
    def is_open(self) -> bool:
        return self.state.upper() == "OPEN"


class ModelQueueMark(BaseModel):
    """A jump or dequeue memory: the head moved and when."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head: str = ""
    at: str = ""


class ModelQueueGateMark(BaseModel):
    """The clock of one gated base: the fix, its head, when the gate began and whether it lifted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fix: str = ""
    head: str = ""
    since: str = ""
    expired: bool = False


class ModelQueueOutcome(BaseModel):
    """The outcome of a move the caller performed through the enqueue or disarm operation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: str = Field(min_length=1)
    detail: str = ""


class ModelLandingQueuePlanRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: str = Field(description="The tick's stamp, %Y-%m-%dT%H:%M:%SZ.")
    live: tuple[ModelQueueLivePr, ...] = ()
    declared_fixes: dict[str, str] = Field(
        default_factory=dict, description="Declared cause fix short -> why."
    )
    fix_checks: dict[str, tuple[str, ...]] = Field(
        default_factory=dict,
        description="Declared cause fix short -> the blocking checks it fixes.",
    )
    jump_memory: dict[str, ModelQueueMark] = Field(default_factory=dict)
    dequeue_memory: dict[str, ModelQueueMark] = Field(default_factory=dict)
    gate_memory: dict[str, ModelQueueGateMark] = Field(default_factory=dict)
    outcomes: dict[str, ModelQueueOutcome] = Field(
        default_factory=dict,
        description="'queue_jump:<short>' or 'red_base_dequeue:<short>' -> outcome.",
    )


class ModelQueueJump(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    short: str
    head: str
    why: str


class ModelQueueDequeue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    short: str
    head: str
    gate: str
    fix: str


class ModelQueueRow(BaseModel):
    """A decision-log row: kind, subject, head, outcome, detail."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    subject: str
    head_sha: str
    outcome: str
    detail: str
    red_base_gate: str | None = None


class ModelLandingQueuePlanResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    jumps: tuple[ModelQueueJump, ...] = ()
    dequeues: tuple[ModelQueueDequeue, ...] = ()
    rows: tuple[ModelQueueRow, ...] = ()
    gates: dict[str, str] = Field(
        default_factory=dict, description="Gated base key -> the fix that holds it."
    )
    jump_memory: dict[str, ModelQueueMark] = Field(default_factory=dict)
    dequeue_memory: dict[str, ModelQueueMark] = Field(default_factory=dict)
    gate_memory: dict[str, ModelQueueGateMark] = Field(default_factory=dict)
