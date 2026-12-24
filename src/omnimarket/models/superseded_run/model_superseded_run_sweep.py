# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared types of a superseded-run sweep: request, result and cancel event (OMN-17427).

node_superseded_run_cancel_effect answers them and node_superseded_run_sweep_effect
starts it, so they live here and not in either node.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_superseded_reason import EnumSupersededReason


class ModelSupersededRunCancelledEvent(BaseModel):
    """Emitted once per cancelled run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repo: str
    run_id: int
    reason: EnumSupersededReason
    workflow_name: str
    event: str
    head_sha: str
    pr_number: int | None = None
    current_head_sha: str | None = None
    base_branch: str | None = None
    dry_run: bool = False


class ModelSupersededRunSweepRequest(BaseModel):
    """Sweep one repository's queued and in-progress runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repo: str = Field(description="owner/name")
    dry_run: bool = Field(
        default=False, description="Decide and report; cancel nothing."
    )


class ModelSupersededRunSkip(BaseModel):
    """A selected run GitHub did not cancel."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int
    http_status: int
    detail: str


class ModelSupersededRunSweepResult(BaseModel):
    """What one sweep read, decided and cancelled.

    cancelled holds one event per cancelled run (in dry_run, per run that
    would be). read_error is set when the run list could not be read, and
    nothing is cancelled then.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repo: str
    dry_run: bool
    runs_read: int
    cancelled: tuple[ModelSupersededRunCancelledEvent, ...] = ()
    not_cancelled: tuple[ModelSupersededRunSkip, ...] = ()
    unjudged_merge_group_runs: int = 0
    read_error: str | None = None
    reader_identity: str = Field(
        default="",
        description="The identity the reads were sent as and why, e.g. ``app: onexbot-pr-reader``; empty when the caller supplied the transport.",
    )
