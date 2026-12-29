# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, state and result of the landing pass's contract heal."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.landing_decision import ModelLandingDraftStep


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


class ModelHealState(BaseModel):
    """The heal's memory between ticks; it travels on the request and the result, never in a file on one host."""

    model_config = ConfigDict(extra="forbid")

    memo: dict[str, ModelHealEntry] = Field(default_factory=dict)
    repos: dict[str, ModelHealRepoState] = Field(default_factory=dict)


class ModelPrLandingHealRequest(BaseModel):
    """The conflicted product PRs of one tick the heal may push to, with what the controller read about each."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["contract_heal"]
    tick: int = 0
    targets: dict[str, str] = Field(
        description="Subject (repo#n) to the head the tick read it at."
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
    draft_steps: tuple[ModelLandingDraftStep, ...] = Field(
        default=(),
        description=(
            "The decision's planned draft steps (OMN-27838). A join of a conflicting head is a target too; "
            "head_refs and bases name it as for any target."
        ),
    )
    settings: ModelHealSettings = Field(default_factory=ModelHealSettings)
    state: ModelHealState = Field(
        default_factory=ModelHealState,
        description="The state the previous pass returned.",
    )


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
