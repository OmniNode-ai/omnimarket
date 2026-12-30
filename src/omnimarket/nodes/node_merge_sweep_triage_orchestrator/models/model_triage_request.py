# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for node_merge_sweep_triage_orchestrator [OMN-8959, OMN-8987, OMN-8988].

Contains:
- ModelTriageRequest: input to the orchestrator
- ModelAutoMergeArmCommand: emitted for Track A-update PRs that are CLEAN + APPROVED
- ModelRebaseCommand: emitted for PRs that are BEHIND + need rebase
- ModelCiRerunCommand: emitted for PRs that are BLOCKED + checks failing
- ModelThreadReplyCommand: Phase 2 — LLM-routed thread reply (OMN-8987)
- ModelConflictHunkCommand: Phase 2 — LLM-routed conflict resolution (OMN-8987)
- ModelCiFixCommand: Phase 2 — LLM-routed CI fix (OMN-8987)
"""

from __future__ import annotations

from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.merge_sweep.model_merge_sweep_result import ModelMergeSweepResult


class ModelTriageRequest(BaseModel):
    """Input to the triage orchestrator. Contains the full classification result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    classification: ModelMergeSweepResult
    run_id: UUID
    correlation_id: UUID
    total_prs: int = Field(
        default=0,
        description="Total number of PRs in this sweep run (set by orchestrator from len(classified)).",
    )
    emit_pr_polish_commands: bool = Field(
        default=True,
        description="Emit a pr_polish command for every Track B PR in addition to specialized remediation commands.",
    )
    dry_run: bool = Field(
        default=True,
        description="When true, emitted pr_polish commands run without push/automerge side effects.",
    )


class ModelAutoMergeArmCommand(BaseModel):
    """Command to arm auto-merge via GraphQL enablePullRequestAutoMerge SQUASH.

    Emitted for PRs: Track A-update, not draft, MERGEABLE, CLEAN, APPROVED, checks passing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int
    repo: str  # "owner/name"
    pr_node_id: str  # GitHub GraphQL node ID (PR_kwXXXXXX)
    head_ref_name: str
    correlation_id: UUID
    run_id: UUID
    total_prs: int


class ModelRebaseCommand(BaseModel):
    """Command to rebase a PR branch onto its base.

    Emitted for PRs that are BEHIND main (Track A-update APPROVED+BEHIND, or Track B BEHIND+failing).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int
    repo: str  # "owner/name"
    head_ref_name: str
    base_ref_name: str
    head_ref_oid: str  # current SHA at time of emission (for force-with-lease)
    correlation_id: UUID
    run_id: UUID
    total_prs: int


class ModelCiRerunCommand(BaseModel):
    """Command to re-trigger CI on a PR.

    Two emit conditions (both Track B, MERGEABLE, BLOCKED):

    * ``retrigger_mode="rerun_failed"`` (default) — checks are *failing*; rerun
      the most recent failed workflow run (stale-CI hypothesis). ``run_id_github``
      identifies that run.
    * ``retrigger_mode="empty_commit"`` — a required workflow produced ZERO runs
      on HEAD (GitHub dropped the workflow-dispatch event), so there is nothing
      to rerun. The effect pushes an empty commit on ``head_branch`` to re-fire
      the dropped events (OMN-13416). ``run_id_github`` is empty in this mode.
    * ``retrigger_mode="rerun_run"`` (OMN-27739) — re-run the WHOLE workflow run.
      Allowed only when the run is completed and failed, or completed while one
      of its jobs still reads in_progress (a ghost check that never resolves, so
      no failed job exists for rerun-failed-jobs). ``run_id_github`` names the run.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int
    repo: str  # "owner/name"
    run_id_github: str  # GitHub Actions run ID (resolved from statusCheckRollup)
    correlation_id: UUID
    run_id: UUID
    total_prs: int
    retrigger_mode: Literal["rerun_failed", "empty_commit", "rerun_run"] = (
        "rerun_failed"
    )
    head_branch: str = ""  # required when retrigger_mode == empty_commit
    head_sha: str = ""  # required when retrigger_mode == empty_commit
    missing_required_contexts: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_retrigger_variant(self) -> Self:
        """Enforce the required fields for each CI re-trigger variant."""
        if self.retrigger_mode in ("rerun_failed", "rerun_run"):
            if not self.run_id_github:
                raise ValueError(f"{self.retrigger_mode} requires run_id_github")
            return self
        if self.run_id_github:
            raise ValueError("empty_commit requires empty run_id_github")
        if not self.head_branch:
            raise ValueError("empty_commit requires head_branch")
        if not self.head_sha:
            raise ValueError("empty_commit requires head_sha")
        return self


# ---------------------------------------------------------------------------
# Phase 2 command models [OMN-8987] — LLM-routed polish tasks
# routing_policy is always non-None for Phase 2 commands
# ---------------------------------------------------------------------------


class ModelThreadReplyCommand(BaseModel):
    """Command to generate and post an LLM-drafted reply to a PR review thread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int
    repo: str
    thread_comment_ids: list[str]
    correlation_id: UUID
    run_id: str
    routing_policy: dict[str, Any]


class ModelConflictHunkCommand(BaseModel):
    """Command to resolve a merge conflict hunk via LLM patch generation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int
    repo: str
    head_ref_name: str
    base_ref_name: str
    conflict_files: list[str]
    correlation_id: UUID
    run_id: str
    routing_policy: dict[str, Any]


class ModelCiFixCommand(BaseModel):
    """Command to diagnose and patch a failing CI job via LLM."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int
    repo: str
    run_id_github: str
    failing_job_name: str
    correlation_id: UUID
    run_id: str
    routing_policy: dict[str, Any]
