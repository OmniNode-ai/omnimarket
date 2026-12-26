# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed I/O and overlay of node_job_log_filler_effect (OMN-23032).

The filler reads the PR watcher's state, picks the jobs that decide a merge, and has one
reader fetch each job's log into the job-log cache the gateway's ``job-log-cached`` read
answers from. Every deployment setting lives in :class:`ModelJobLogFillerOverlay`; no key
has a default, so an absent key refuses the load and names it.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)

OVERLAY_ID = "node_job_log_filler_effect"
OVERLAY_FILE_ENV = "ONEX_JOB_LOG_FILLER_OVERLAY"


class ModelJobLogFillerBusProfile(BaseModel):
    """The in-memory default (readers run here) or the Redpanda lane (readers ask the gateway)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["inmemory", "kafka"]
    lane: str | None = Field(default=None, min_length=1)


class ModelScheduledWorkflow(BaseModel):
    """One workflow whose newest failed default-branch and scheduled runs are filled ahead."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1, description="owner/name")
    workflow: str = Field(min_length=1, description="Workflow file name or id.")
    default_branch: str = Field(min_length=1)
    #: Newest failed runs listed per pass.
    max_runs: int = Field(ge=1)

    @model_validator(mode="before")
    @classmethod
    def contract_workflow_defaults(cls, data: object) -> object:
        """A workflow that names no run count takes the node contract's ``workflow_defaults``."""
        return lay_contract_section_under(
            "node_job_log_filler_effect", "workflow_defaults", data
        )


class ModelJobLogFillerOverlay(BaseModel):
    """Every setting a fill pass reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Owner the watcher's bare repository names belong to (``omnimarket`` -> ``<owner>/omnimarket``).
    github_owner: str = Field(min_length=1)
    #: Environment variable naming the PR watcher's state file on this host.
    watcher_state_env: str = Field(min_length=1)
    #: Watcher classes whose open pull requests have merge-relevant runs.
    pr_classes: tuple[str, ...] = Field(min_length=1)
    #: Jobs that decide a merge even when green, matched by exact name (may be empty).
    always_job_names: tuple[str, ...]
    #: Most live log reads one pass makes; the rest wait for the next pass.
    max_reads_per_pass: int = Field(ge=1)
    #: Readers running at once.
    reader_concurrency: int = Field(ge=1)
    #: Bytes of the log's end a read keeps in its reply (the cache keeps the whole log).
    reply_tail_bytes: int = Field(ge=1)
    reply_timeout_seconds: float = Field(gt=0)
    #: A log a pass confirmed cached is not probed again until this many seconds have passed. A probe over
    #: the bus is a round trip the gateway answers one at a time (measured 2026-11-09: about 0.25 s each,
    #: 841 probes in about four minutes), so probing every open run on every tick does not fit a tick.
    reprobe_seconds: int = Field(ge=1)
    #: Seconds a job whose log the gateway answered HTTP 404 is not read again; absent means no hold
    #: (the earlier behaviour), so the overlay may land after the code.
    not_found_hold_seconds: int | None = Field(default=None, ge=1)
    #: Wall-clock seconds after which a pass starts no further probe or read and returns what it holds (OMN-22518).
    #: A probe is a round trip the gateway answers one at a time (measured 2026-11-09 on h051: median 2.4 s with
    #: six readers, 886 runs to probe), so a pass that probes every run before it fills any never ended inside
    #: the unit's run limit. The budget plus ``reply_timeout_seconds`` (the longest read in flight when it ends)
    #: must stay under the unit's ``run_timeout_s``; the runs a pass leaves are taken, newest first, by the next.
    pass_budget_seconds: float = Field(default=240.0, gt=0)
    #: Environment variable naming the state directory of this host (the unit sets it); the red-facts records live under it (OMN-23832).
    red_facts_state_env: str = Field(min_length=1)
    #: Directory under that state directory holding one record per red head and job.
    red_facts_subdir: str = Field(min_length=1)
    #: Bytes of a red job's log end read to build its record (the cache keeps the whole log).
    red_facts_tail_bytes: int = Field(ge=1)
    #: Most failure lines one record keeps (the last ones) and the characters each line keeps.
    red_facts_max_lines: int = Field(ge=1)
    red_facts_line_chars: int = Field(ge=1)
    #: Most bytes of a red job's log, taken from its end in cache-only windows, the record is built from. A job with a
    #: service container ends its log with that container's output, so the last window alone misses the failing step.
    red_facts_max_log_bytes: int = Field(default=1048576, ge=1)
    #: Seconds between two ticks of the filler unit; a not-cached answer of ``onex scm job-log`` names the wait.
    filler_tick_seconds: int = Field(default=120, ge=1)
    #: Runs one batched cache probe covers when the reader can probe in batches (one round trip per batch, not per run).
    probe_batch_size: int = Field(default=50, ge=1)
    #: Environment variable naming a JSON list of ``owner/name#number`` pull requests that hold a live CLAIM or a handoff;
    #: their red jobs are filled before every other red job. Absent: no ownership ordering.
    owned_prs_file_env: str | None = Field(default=None, min_length=1)
    #: Oldest ``last_tick`` (seconds before now) of the PR watcher state a pass will read; an older state's writer
    #: has stopped, so the pass ends failed instead of reporting coverage over a frozen world. An overlay that omits
    #: the key gets 3600; only an explicit null turns the bound off.
    max_state_age_seconds: int | None = Field(default=3600, ge=1)
    #: Share of merge-relevant runs whose log must be cached after a pass; below it the tick writes an alarm row.
    coverage_floor: float | None = Field(default=None, ge=0, le=1)
    #: Workflows whose runs have no pull request (schedule and default branch) and are filled ahead; each costs
    #: one run list and one job list per listed run on every pass. Empty: only pull request runs.
    scheduled_workflows: tuple[ModelScheduledWorkflow, ...] = ()
    profiles: dict[str, ModelJobLogFillerBusProfile] = Field(min_length=1)
    default_profile: str = Field(min_length=1)

    def profile(self, name: str | None) -> ModelJobLogFillerBusProfile:
        key = name or self.default_profile
        if key not in self.profiles:
            raise ValueError(
                f"no bus profile {key!r}; the overlay has {sorted(self.profiles)}"
            )
        return self.profiles[key]


class EnumJobLogFillReason(StrEnum):
    RED = "red"
    NAMED = "named"
    SCHEDULED = "scheduled"


class ModelMergeRelevantRun(BaseModel):
    """One job whose log a pass fills.

    Either a job of an open pull request's current head that decides its merge, or a failed
    job of a run with no pull request (``reason`` scheduled; it carries ``run_id``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(description="owner/name")
    pr_number: int | None = Field(default=None, ge=1)
    run_id: int | None = Field(default=None, ge=1)
    head_sha: str
    job_name: str
    job_id: int = Field(ge=1)
    reason: EnumJobLogFillReason


class EnumJobLogFillOutcome(StrEnum):
    FILLED = "filled"
    ALREADY_CACHED = "already_cached"
    FAILED = "failed"
    HELD_NOT_FOUND = "held_not_found"


class ModelJobLogHold(BaseModel):
    """When a pass last saw the gateway answer a job's log HTTP 404, and why it held the job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    held_at: float
    cause: str = Field(min_length=1, max_length=500)


class ModelJobLogFillItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run: ModelMergeRelevantRun
    outcome: EnumJobLogFillOutcome
    total_bytes: int | None = None
    error: str | None = Field(default=None, max_length=2000)


class EnumJobLogFillStatus(StrEnum):
    """``completed``: no read failed. ``partial``: some failed. ``failed``: all failed or the pass could not start."""

    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class ModelJobLogFillRequest(BaseModel):
    """One fill pass; every limit comes from the overlay."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(default_factory=uuid4)
    profile: str | None = None
    repos: tuple[str, ...] = Field(
        default=(), description="Narrow the pass to these owner/name repositories."
    )
    max_reads: int | None = Field(
        default=None,
        ge=1,
        description="Lower the overlay's per-pass cap, never raise it.",
    )


class ModelJobLogFillResult(BaseModel):
    """The pass's terminal event payload."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    status: EnumJobLogFillStatus
    profile: str
    watcher_tick: str | None = None
    cache_path: str | None = Field(
        default=None,
        description="The job-log cache root the in-memory profile filled; a gateway's root is its own.",
    )
    considered: int = Field(ge=0, description="Merge-relevant runs found.")
    filled: int = Field(ge=0)
    already_cached: int = Field(ge=0)
    failed: int = Field(ge=0)
    deferred: int = Field(
        ge=0,
        description="Runs left for the next pass by the read cap or the pass budget.",
    )
    held_not_found: int = Field(
        default=0,
        ge=0,
        description="Runs not read because an earlier read of their log answered HTTP 404 and the hold interval has not passed.",
    )
    budget_exhausted: bool = Field(
        default=False,
        description="True when the pass budget ended the pass before every run was reached.",
    )
    stale_skipped: int = Field(
        ge=0, description="Pull requests whose CI record is not of their current head."
    )
    records_written: int = Field(
        default=0, ge=0, description="Red-facts records this pass wrote (OMN-23832)."
    )
    owned_first: int = Field(
        default=0,
        ge=0,
        description="Runs ordered ahead of the rest because their pull request holds a live CLAIM or a handoff.",
    )
    records_failed: int = Field(
        default=0,
        ge=0,
        description="Red jobs whose record could not be built or written; the fill itself still counts.",
    )
    state_file: str | None = Field(
        default=None,
        description="The watcher state file a pass refused as too old (set only with state_age_seconds).",
    )
    state_age_seconds: int | None = Field(
        default=None, ge=0, description="Age of that file's last_tick when refused."
    )
    scheduled_errors: tuple[str, ...] = Field(
        default=(),
        description="One line per scheduled workflow whose runs could not be listed.",
    )
    items: tuple[ModelJobLogFillItem, ...] = ()
    error: str | None = Field(default=None, max_length=2000)


__all__ = [
    "OVERLAY_FILE_ENV",
    "OVERLAY_ID",
    "EnumJobLogFillOutcome",
    "EnumJobLogFillReason",
    "EnumJobLogFillStatus",
    "ModelJobLogFillItem",
    "ModelJobLogFillRequest",
    "ModelJobLogFillResult",
    "ModelJobLogFillerBusProfile",
    "ModelJobLogFillerOverlay",
    "ModelJobLogHold",
    "ModelMergeRelevantRun",
    "ModelScheduledWorkflow",
]
