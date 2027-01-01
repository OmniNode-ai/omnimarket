# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input and answer of the run-line rules (OMN-28167)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_superseded_run_cancel_effect.models.model_superseded_run import (
    ModelSupersededRun,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.models.model_workflow_run_fact import (
    ModelWorkflowRunFact,
)


class ModelRunLineRequest(BaseModel):
    """What one sweep read of a repository's runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: datetime
    live: tuple[ModelWorkflowRunFact, ...] = Field(
        description="The pending, queued and in-progress runs."
    )
    cancelled: tuple[ModelWorkflowRunFact, ...] = ()
    superseded: tuple[ModelSupersededRun, ...] = Field(
        default=(), description="The runs the supersede rule already selected."
    )
    live_heads: dict[int, str | None] = Field(
        default_factory=dict,
        description="PR number -> head of the open PR; None when it is not open.",
    )
    head_runs: tuple[ModelWorkflowRunFact, ...] = Field(
        default=(), description="Every run of the live heads, finished ones included."
    )


class ModelRunLineDecision(BaseModel):
    """The runs to cancel, the runs to start again, and what is still to be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cancel: tuple[ModelSupersededRun, ...] = ()
    restart: tuple[ModelWorkflowRunFact, ...] = ()
    candidates: tuple[ModelWorkflowRunFact, ...] = Field(
        default=(),
        description="Cancelled runs that may start again once their PR's live head and its runs are read.",
    )
    changes_to_read: tuple[int, ...] = Field(
        default=(),
        description="The candidates' PR numbers, newest run first, at most the contract's max_changes_read.",
    )
