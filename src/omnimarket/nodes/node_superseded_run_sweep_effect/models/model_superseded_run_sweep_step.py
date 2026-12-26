# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, outcomes and result of one landing-pass superseded-run sweep step (OMN-27690)."""

from __future__ import annotations

from importlib.resources import files
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.superseded_run.model_superseded_run_sweep import (
    ModelSupersededRunSweepResult,
)

_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_superseded_run_sweep_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["sweep_step_bounds"]


class ModelSupersededRunSweepStepRequest(BaseModel):
    """One tick: each repository holding an open PR with its open PRs' (short, head) pairs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    tick: int
    heads: dict[str, tuple[tuple[str, str], ...]] = Field(default_factory=dict)
    budget_s: float = Field(
        default=_BOUNDS["budget_s"],
        ge=0.0,
        description="Wall seconds one sweep may take.",
    )
    workers: int = Field(
        default=_BOUNDS["workers"], ge=1, description="Runs in flight together."
    )
    run_timeout_s: float = Field(
        default=_BOUNDS["run_timeout_s"],
        gt=0.0,
        description="Wall seconds one repository's run may take.",
    )
    dry_run: bool = Field(
        default=False,
        description="Read and decide as usual; the cancel node cancels nothing.",
    )


class ModelSweepRun(BaseModel):
    """What starting the cancel node for one repository gave back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    result: ModelSupersededRunSweepResult | None = None
    failure: str = ""
    elapsed_s: float = 0.0
    timed_out: bool = False
    capped: bool = Field(
        default=False,
        description="The tick's budget cut the run short; no node failure.",
    )


class ModelSweepOutcome(BaseModel):
    """One row the landing pass records: kind and outcome as the controller recorded them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    outcome: str
    subject: str = ""
    repos: tuple[str, ...] = ()
    detail: str = ""
    elapsed_s: float | None = None
    run_id: int | None = None
    reason: str | None = None
    head_sha: str | None = None
    sweep_tick: int | None = None


class ModelSupersededRunSweepStepResult(BaseModel):
    """The rows of the step and whether it started a sweep this tick."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcomes: tuple[ModelSweepOutcome, ...] = ()
    started: bool = False
