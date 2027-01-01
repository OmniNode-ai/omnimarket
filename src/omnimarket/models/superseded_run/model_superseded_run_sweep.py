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
    forced: bool = Field(default=False, description="Cancelled by force (OMN-28167).")
    dry_run: bool = False


class ModelSupersededRunSweepRequest(BaseModel):
    """Sweep one repository's waiting, queued and in-progress runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repo: str = Field(description="owner/name")
    dry_run: bool = Field(
        default=False, description="Decide and report; cancel nothing."
    )


class ModelSupersededRunSkip(BaseModel):
    """A selected run GitHub did not cancel, or did not start again."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int
    http_status: int
    detail: str


class ModelSupersededRunRestart(BaseModel):
    """A cancelled run at a change's live head that was started again (OMN-28167)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int
    workflow_name: str
    head_sha: str
    pr_number: int
    run_attempt: int = Field(description="The attempt that was cancelled.")


class ModelSupersededRunSweepResult(BaseModel):
    """What one sweep read, decided and cancelled.

    cancelled holds one event per cancelled run (in dry_run, per run that
    would be). read_error is set when the run list could not be read, and
    nothing is cancelled then. restarted holds one row per cancelled run started
    again; restart_read_error is set when a read of that rule failed, and then
    the runs it was for are left as they are.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repo: str
    dry_run: bool
    runs_read: int
    cancelled: tuple[ModelSupersededRunCancelledEvent, ...] = ()
    not_cancelled: tuple[ModelSupersededRunSkip, ...] = ()
    restarted: tuple[ModelSupersededRunRestart, ...] = ()
    not_restarted: tuple[ModelSupersededRunSkip, ...] = ()
    restart_read_error: str | None = None
    unjudged_merge_group_runs: int = 0
    read_error: str | None = None
    reader_identity: str = Field(
        default="",
        description="The identity the reads were sent as and why, e.g. ``app: onexbot-pr-reader``; empty when the caller supplied the transport.",
    )
