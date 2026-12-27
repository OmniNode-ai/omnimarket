# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, state and result of the landing pass's heals."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelHealSettings(BaseModel):
    """The heal knobs, resolved by the caller from the settings store (never from the process environment)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    budget_s: float = Field(
        default=240.0, ge=0, description="Seconds of heals one tick may start."
    )
    backoff_ticks: int = Field(
        default=3,
        ge=1,
        description="Ticks a head waits after one heal made no progress.",
    )
    backoff_cap_ticks: int = Field(
        default=24, ge=1, description="The cap of the doubling backoff."
    )
    repo_trip: int = Field(
        default=2,
        ge=1,
        description="Heals in a row failing in one repository that suspend it.",
    )
    autobind_max_per_head: int | None = Field(
        default=None,
        ge=1,
        description="Autobind re-drives one pull request head may get; the contract's value when unset.",
    )


class ModelHealEntry(BaseModel):
    """One target's backoff entry: the head that made no progress and its tries in a row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    head: str
    base: str = ""
    fails: int = 1
    tick: int = 0
    outcome: str = "refused"


class ModelHealRepoState(BaseModel):
    """One repository's heals in a row that failed, and the detached heals still running there."""

    model_config = ConfigDict(extra="forbid")

    fails: int = 0
    tick: int = 0
    detail: str = ""
    running: dict[str, str] = Field(default_factory=dict)


class ModelAutobindDispatch(BaseModel):
    """One autobind re-drive the node asked for, for one head and the batch window that declined it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    window: int
    at: str = ""
    outcome: str


class ModelHealState(BaseModel):
    """The heal's memory between ticks; it travels on the request and the result, never in a file on one host."""

    model_config = ConfigDict(extra="forbid")

    memo: dict[str, ModelHealEntry] = Field(default_factory=dict)
    repos: dict[str, ModelHealRepoState] = Field(default_factory=dict)
    window_memo: dict[str, ModelHealEntry] = Field(default_factory=dict)
    autobind_seen: dict[str, int] = Field(
        default_factory=dict,
        description="subject@head to the batch window that declined that head.",
    )
    autobind_dispatched: dict[str, tuple[ModelAutobindDispatch, ...]] = Field(
        default_factory=dict
    )


class ModelHealMergeRow(BaseModel):
    """The cells of one of the tick's earlier outcome rows that the merge-conflict heal reads."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    kind: str
    subject: str
    head_sha: str = ""
    outcome: str
    detail: str = ""


class ModelPrLandingHealRequest(BaseModel):
    """The pull requests of one tick an operation may act on, with what the caller read about each."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal[
        "contract_heal", "window_heal", "merge_conflict_heal", "autobind_redrive"
    ]
    tick: int = 0
    targets: dict[str, str] = Field(
        description=(
            "Subject (repo#n) to the head the tick read it at: the conflicting product PRs (contract_heal), the "
            "conflicting batch windows (window_heal), the PRs a heal may push to (merge_conflict_heal) or the "
            "landable PRs with no companion (autobind_redrive)."
        )
    )
    head_refs: dict[str, str] = Field(default_factory=dict)
    bases: dict[str, str] = Field(default_factory=dict)
    holds: dict[str, str] = Field(
        default_factory=dict,
        description="Subject to the reason a close hold or claim holds it.",
    )
    leased: tuple[str, ...] = Field(
        default=(), description="Subjects a landing worker holds a lease on."
    )
    settings: ModelHealSettings = Field(default_factory=ModelHealSettings)
    state: ModelHealState = Field(
        default_factory=ModelHealState,
        description="The state the previous pass returned.",
    )
    open_subjects: tuple[str, ...] = Field(
        default=(),
        description="Subjects still open beyond the targets; their memory is kept.",
    )
    base_head: str = Field(
        default="",
        description="window_heal: the windows' base head; empty when unread, so no backed-off window is retried.",
    )
    merge_rows: tuple[ModelHealMergeRow, ...] = Field(
        default=(), description="merge_conflict_heal: this tick's earlier rows."
    )
    elapsed_s: float = Field(
        default=0.0, description="merge_conflict_heal: seconds the tick has spent."
    )
    tick_budget_s: float | None = Field(
        default=None, description="merge_conflict_heal: the tick's seconds."
    )
    declines: dict[str, str] = Field(
        default_factory=dict,
        description="autobind_redrive: subject to the newest autobind outcome summary read on its current head.",
    )
    window_states: dict[int, str] = Field(
        default_factory=dict,
        description="autobind_redrive: batch window number to MERGED, CLOSED, OPEN or UNKNOWN.",
    )
    read_budget: int = Field(
        default=0, description="autobind_redrive: dispatches the quota leaves."
    )
    now: str = Field(default="", description="autobind_redrive: the tick's time.")


class ModelHealOutcome(BaseModel):
    """One outcome row, in the shape the controller writes to its decision log."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str = "contract_heal"
    subject: str
    head_sha: str
    lease_id: int | None = None
    outcome: str
    detail: str = ""
    elapsed_s: float = 0.0
    suspended_repo: bool = False
    merge_refused: bool = False
    window: str = ""
    window_state: str = ""


class ModelPrLandingHealResult(BaseModel):
    """The outcome rows and the PRs whose heal is pending, which the decision sees at the head they replaced."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcomes: tuple[ModelHealOutcome, ...] = ()
    contract_healed: dict[str, str] = Field(default_factory=dict)
    state: ModelHealState = Field(default_factory=ModelHealState)
    terminal_failure_cause: str | None = Field(
        default=None,
        description="Why the pass could not run; the runtime then publishes it on the failure terminal.",
    )
