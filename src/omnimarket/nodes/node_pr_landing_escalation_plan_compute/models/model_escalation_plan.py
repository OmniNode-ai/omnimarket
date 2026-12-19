# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The escalation plan of one landing tick, its delivery and the release of a misparked cause.

The reading that finds a PR spent of its worker budget (its candidate, its stage, the head it was read at) is done
before this node; the request carries its outcome. The plan decides which stage starts this tick inside the worker
bounds; the delivery turns each planned stage into the row the tick records; the release returns a cause parked on a
refused result to per-PR workers.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Stage = Literal["superseded", "conflict", "triage", "decide"]
WORKER_STAGES: tuple[str, ...] = ("conflict", "triage", "decide")
OWNER = "OmniNode-ai"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelEscalationPolicy(_Frozen):
    max_workers: int = Field(default=0, ge=0)
    max_workers_per_repo: int = Field(default=0, ge=0)
    lease_seconds: int = Field(default=2700, ge=1)
    load_pause_threshold: float | None = None


class ModelEscalationLease(_Frozen):
    """A lease the pool already holds (a PR key or a cause key), counted against the worker bounds."""

    pr: str
    lease_id: int
    brief_class: str = ""
    engine: str = ""
    dispatched_at: str = ""
    deadline_at: str = ""
    dispatch_head: str = ""


class ModelEscalationCandidate(_Frozen):
    short: str = Field(min_length=3, description="The watcher's key, repo#n.")
    head: str = Field(
        description="The live head the candidate was read at; empty when unread."
    )
    base: str = "dev"
    stage: Stage
    why: str = ""
    reserved: bool = Field(
        default=False,
        description="Green on its own checks, or red only on a merge-queue ejection: takes a reserve slot.",
    )
    leased: bool = False
    acted: bool = Field(
        default=False, description="The decision acts on this PR itself this tick."
    )
    hold: str = Field(
        default="",
        description="A cause-result escalation hold already read for this stage.",
    )
    red_checks: tuple[str, ...] = ()


class ModelEscalationPlanRequest(_Frozen):
    now: str
    policy: ModelEscalationPolicy
    available_engines: tuple[str, ...] = ()
    escalation_engine: str
    load1: float = 0.0
    fixer_hold: tuple[str, ...] = ()
    reserve: int = Field(default=2, ge=0)
    leases: tuple[ModelEscalationLease, ...] = ()
    next_lease_id: int = Field(default=1, ge=1)
    candidates: tuple[ModelEscalationCandidate, ...] = ()


class ModelEscalationBrief(_Frozen):
    brief_class: str
    pr: str
    head_sha: str
    lease_id: int
    engine: str
    deadline_at: str
    stage: Stage
    base: str


class ModelEscalationAction(_Frozen):
    kind: Literal["dispatch_worker"] = "dispatch_worker"
    subject: str
    head_sha: str
    lease_id: int
    brief: ModelEscalationBrief


class ModelEscalationPlanItem(_Frozen):
    stage: Stage
    short: str
    head: str
    base: str = ""
    lease_id: int | None = None
    action: ModelEscalationAction | None = None


class ModelEscalationSummary(_Frozen):
    superseded: tuple[str, ...] = ()
    conflict: tuple[str, ...] = ()
    triage: tuple[str, ...] = ()
    decide: tuple[str, ...] = ()
    waiting: tuple[str, ...] = ()
    in_flight: tuple[str, ...] = ()


class ModelEscalationPlanResult(_Frozen):
    plan: tuple[ModelEscalationPlanItem, ...]
    leases: tuple[ModelEscalationLease, ...]
    next_lease_id: int
    summary: ModelEscalationSummary


class ModelSpawnOutcome(_Frozen):
    """The worker start's own answer for one lease (the start is the spawn node's)."""

    lease_id: int
    pid: int | None = None
    error: str = ""


class ModelSupersededFacts(_Frozen):
    """The net-diff reading of a spent PR: its state and head, its diff size, and whether its change is on the base."""

    state: str
    head: str
    additions: int = 0
    deletions: int = 0
    changed_files: int = 0
    on_base: bool | None = None
    close_hold: str = ""
    claim_ok: bool = True
    claim_detail: str = ""
    unread: bool = False


class ModelEscalationDeliverRequest(_Frozen):
    plan: tuple[ModelEscalationPlanItem, ...]
    live_heads: dict[str, str] = Field(default_factory=dict)
    landed: tuple[str, ...] = ()
    spawns: tuple[ModelSpawnOutcome, ...] = ()
    superseded: dict[str, ModelSupersededFacts] = Field(default_factory=dict)
    shared_base_wait: tuple[str, ...] = ()


class ModelEscalationRow(_Frozen):
    kind: str
    subject: str
    head_sha: str
    lease_id: int | None = None
    outcome: str
    detail: str = ""


class ModelEscalationClose(_Frozen):
    short: str
    head: str
    base: str
    why: str


class ModelEscalationDeliverResult(_Frozen):
    rows: tuple[ModelEscalationRow, ...]
    spawn_leases: tuple[int, ...] = ()
    closes: tuple[ModelEscalationClose, ...] = ()


class ModelParkedCause(_Frozen):
    key: str
    outcome: str = ""
    parked_until: str | None = None
    last_kind: str = Field(
        default="", description="The kind of the newest result the cause's worker left."
    )
    refused: bool = False
    vet_refusal: str = Field(
        default="",
        description="Why the controller's vetting refuses that result; empty: accepted.",
    )
    members: tuple[str, ...] = ()


class ModelMisparkedReleaseRequest(_Frozen):
    leased: tuple[str, ...] = ()
    causes: tuple[ModelParkedCause, ...] = ()


class ModelMisparkedReleaseResult(_Frozen):
    released: tuple[str, ...]
    members_reset: tuple[str, ...]
    rows: tuple[ModelEscalationRow, ...]
