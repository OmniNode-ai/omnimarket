# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelLandingFacts: the input of the landing decision.

One consistent snapshot per tick, read beforehand by effects: GitHub truth for
every PR and companion in scope, the process table probe of every live lease,
the worker result files, the producer's acknowledgements and failures, and the
controller's own state as it last wrote it. The decision itself does no I/O
and reads no clock: ``observed_at`` is the moment the snapshot describes, and
deadlines and grace periods are compared against it.

The shared-cause inputs (each red check's failure annotation, when a gate
began, the fixer HOLD rows, the floor alarm's breach set, the CLAIMs that name
a cause, RELEASE rows naming a parked cause) are all optional with empty
defaults, so a snapshot without them decides exactly as before.

Typed no-new-commits update responses and external shared-check verdicts are
also optional effect observations. Without them the node cannot infer either
class from an arbitrary refusal, a base push or a PR head alone.
"""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_downstream_gate import ModelDownstreamGateFact
from omnimarket.models.model_landing_binding_verdict import (
    ModelLandingBindingVerdictRow,
)
from omnimarket.models.model_landing_review import (
    ModelLandingReviewFacts,
)
from omnimarket.models.review_finding_disposition.model_review_finding_disposition_event import (
    ModelReviewFindingDispositionEntry,
)
from omnimarket.nodes.node_lane_model_policy_compute.handlers.handler_lane_model_policy import (
    lane_model_refusal,
    load_policy,
    require_lane_model,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingCi,
    EnumLandingEngine,
    EnumLandingExternalBlockerKind,
    EnumLandingGateReason,
    EnumLandingMergeState,
    EnumLandingPrState,
    EnumLandingPushMode,
    EnumLandingRedClass,
    EnumLandingRefUpdateKind,
    EnumLandingResultKind,
    EnumLandingSuspension,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_draft_step import (
    ModelLandingWholeTestsFact,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_exhaustion_owner import (
    ModelLandingExhaustionOwner,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_lab_check import (
    ModelLandingLabCheckFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_lab_line import (
    ModelLandingLabLineFact,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_liveness import (
    ModelLandingLivenessFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_merged_tree import (
    ModelLandingMergedTreeFact,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    CAUSE_KEY_PATTERN,
    KEY_PATTERN,
    PR_KEY_PATTERN,
    REPO_PATTERN,
    SHA_PATTERN,
    SUBJECT_PATTERN,
    ModelLandingControllerState,
    ModelLandingMemberRef,
)
from omnimarket.nodes.node_pr_landing_decision_compute.overlay import (
    load_exhaustion_owner,
    load_unworked_red_seconds,
)

FIXER_HOLD_ALL = "all"


class ModelLandingBlockerRef(BaseModel):
    """One ref that can block a PR, with the state it was read in (R3, R8).

    A merge-order parent, a stacked base, a HOLD, RELEASE or RULING row naming
    the PR, or the ref an ``external_blocker`` result named. The blocker
    fingerprint is the hash of these, sorted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(..., min_length=1)
    state: str = Field(..., min_length=1)
    head_sha: str | None = Field(default=None, pattern=SHA_PATTERN)


class ModelLandingExternalJudged(BaseModel):
    """An external blocker a worker judged for this PR at one head (OMN-22921).

    The controller's own memory of it (its sidecar's ``external_judged``): the ref the worker named,
    the blocker kind, the head it judged at and when. The decision holds the PR from a worker while
    the judgement stands: same head, a declared kind, the ref still open in ``blocker_refs`` and, for
    a kind that is not unbounded, inside the policy's ``external_gate_hours``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(..., min_length=1, description="The blocking ref, repo#n.")
    kind: str = Field(
        ..., min_length=1, description="The blocker kind the worker named."
    )
    head_sha: str = Field(
        ..., pattern=SHA_PATTERN, description="The head the worker judged it at."
    )
    judged_at: datetime


class ModelLandingRefUpdate(BaseModel):
    """GitHub's record of one update to the PR's head ref."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before_sha: str = Field(..., pattern=SHA_PATTERN)
    after_sha: str = Field(..., pattern=SHA_PATTERN)
    kind: EnumLandingRefUpdateKind
    at: datetime


class ModelLandingRerunRun(BaseModel):
    """A workflow run re-run on the PR (for a rerun ``fix_attempt``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int = Field(..., ge=1)
    head_sha: str = Field(..., pattern=SHA_PATTERN)
    created_at: datetime


class ModelLandingUpdateNoNewCommits(BaseModel):
    """Effect readback of update-branch's transient 422 no-new-commits response.

    Other 422 responses (conflict, moved head, invalid request) are not this
    fact. The collector supplies the attempted head and response time.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    head_sha: str = Field(..., pattern=SHA_PATTERN)
    at: datetime


class ModelLandingSharedCheckVerdict(BaseModel):
    """An external verdict a shared check reads, already observed by an effect.

    ``verdict_id`` identifies the verdict run and attempt, not the PR head or
    the base SHA. A base push alone is not evidence that the check is fixed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., pattern=REPO_PATTERN)
    check: str = Field(..., min_length=1)
    verdict_id: str = Field(..., min_length=1)
    green: bool
    at: datetime


class ModelLandingPrFacts(BaseModel):
    """GitHub truth for one product PR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    head_sha: str = Field(..., pattern=SHA_PATTERN)
    head_ref: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        min_length=1,
        description=(
            "The head branch, read with head_sha (OMN-27838). A conflicting draft join pushes to it."
        ),
    )
    base_ref: str | None = Field(
        default=None,
        min_length=1,
        description="The base branch, read with head_sha (OMN-28008).",
    )
    base_sha: str | None = Field(
        default=None,
        pattern=SHA_PATTERN,
        description=(
            "The base branch's head, read with head_sha; an arm or enqueue refuses when "
            "it moved. A row whose read gave none is suspended base_unread (OMN-28008)."
        ),
    )
    state: EnumLandingPrState
    ci: EnumLandingCi
    red_class: EnumLandingRedClass | None = Field(
        default=None, description="Set when ci is red: what clears it."
    )
    red_checks: tuple[str, ...] = Field(
        default=(), description="Names of the red check-runs on the head."
    )
    cancelled_checks: tuple[str, ...] = Field(
        default=(),
        description=(
            "Names of the check-runs on the head whose newest copy is cancelled "
            "(not failed). With merge_state blocked, no red_checks and ci not "
            "pending, a stale cancelled copy holds the merge: refresh once."
        ),
    )
    required_contexts: tuple[str, ...] | None = Field(
        default=None,
        description=(
            "The check contexts the PR's base branch requires, read from its branch protection "
            "and rulesets by the snapshot reader. None is unread: the decision then cannot tell "
            "a required red from any other and holds every red PR as before, naming why."
        ),
    )
    passed_checks: tuple[str, ...] = Field(
        default=(),
        description=(
            "Names of the check-runs on the head whose newest copy passed (success, skipped or "
            "neutral). With required_contexts read, a PR whose reds are all non-required merges "
            "only when every required context is in this set."
        ),
    )
    merge_state: EnumLandingMergeState = EnumLandingMergeState.CLEAN
    lacks_base_head: bool = Field(
        default=False,
        description=(
            "The head does not contain its base branch's newest head, read from "
            "the clone's ancestry (never GitHub's merge state, which reads a PR "
            "BLOCKED, not BEHIND, on a base that is not strict). False when "
            "unread: an unread head is never updated on this evidence."
        ),
    )
    base_repaired: bool = Field(
        default=False,
        description=(
            "A failed check of this head reads success at the base tip, completed after "
            "this head's run of it failed (OMN-27903). Only then is a head its newest Lab "
            "line names updated from an older base. False when unread."
        ),
    )
    merge_queue: bool = Field(
        default=False,
        description=(
            "The PR's base lands through a GitHub merge queue (a repository fact, "
            "whether or not this PR is queued now), which builds each entry on the "
            "latest base: a behind head is queued as it is and the branch is never "
            "updated; only a conflict or the head's own red is worked (OMN-19998, "
            "OMN-20497)."
        ),
    )
    suspensions: tuple[EnumLandingSuspension, ...] = ()
    collaborator: bool = Field(
        default=False, description="A collaborator's PR: never eligible (R2 excluded)."
    )
    runtime: bool = Field(
        default=False, description="Needs the runtime token to land (R6)."
    )
    process_fix: bool = Field(
        default=False, description="Carries the process-fix tag (R4)."
    )
    shared_red_cause: bool = Field(
        default=False,
        description=(
            "The PR is flagged as the cause fix of a shared red (its ticket is marked "
            "shared-red, or it carries a Fix-Cause line): it is decided before every "
            "other PR of its repository on the tick, and a head that stays CONFLICTING "
            "past ``policy.cause_pr_dirty_msg_seconds`` raises one operator MSG per head."
        ),
    )
    priority_class: str | None = Field(
        default=None,
        description=(
            "The lane priority class of the PR's ticket (its Class line, else the "
            "repository rule), a class of the lab placement contract (R4). None, or "
            "a name that is no class: process_fix PRs take the contract's factory "
            "class, every other PR the last class."
        ),
    )
    created_at: datetime
    parents: tuple[str, ...] = Field(
        default=(),
        description="Merge-order parents and a stacked base PR, as repo#pr (R3).",
    )
    open_parents: tuple[str, ...] = Field(
        default=(), description="The subset of parents still open this tick."
    )
    blocker_refs: tuple[ModelLandingBlockerRef, ...] = ()
    external_judged: tuple[ModelLandingExternalJudged, ...] = Field(
        default=(),
        description=(
            "External blockers a worker judged at a head, from the controller's memory of them "
            "(OMN-22921): a standing one holds the PR from a worker, as the controller's external "
            "worker gate does."
        ),
    )
    ref_updates: tuple[ModelLandingRefUpdate, ...] = ()
    rerun_runs: tuple[ModelLandingRerunRun, ...] = ()
    auto_merge_head: str | None = Field(
        default=None,
        pattern=SHA_PATTERN,
        description="The head auto-merge is armed on, if armed.",
    )
    pr_node_id: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "The PR's GraphQL node id, which the GitHub landing effect's arm and "
            "enqueue need (OMN-23405). Unread: the act-mode writer refuses the "
            "merge as no_node_id. The decision never reads it."
        ),
    )
    failed_run_ids: tuple[int, ...] = Field(
        default=(),
        description=(
            "This head's failed workflow run ids, which the GitHub landing "
            "effect's rerun needs (OMN-23405). Empty: the act-mode writer refuses "
            "a rerun as no_run_ids. The decision never reads it."
        ),
    )
    red_annotations: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Red check name -> its failure annotation text on this head; a red "
            "check absent here is unread and never clusters."
        ),
    )
    lab_check: ModelLandingLabCheckFacts | None = Field(
        default=None,
        description=(
            "The lab-bound check this PR needs before it lands (J8, OMN-22919): the "
            "current attempt's identity and every run of the check the collector read. "
            "Only a run on this exact head carrying the current attempt's identity "
            "counts; a pass lets the head merge, a failing, running, missing or "
            "superseded one holds it with its own reason. Absent: decided as before."
        ),
    )
    merged_tree: ModelLandingMergedTreeFact | None = Field(
        default=None,
        description=(
            "What the PR changes against what merged into its base since its merge-base (OMN-21877). A shared "
            "affected area holds the head until a passing merged-tree check names this head and the current base "
            "head. Absent: decided as before, unless policy.merged_tree_read_expected, which holds it as "
            "merged_tree_unread."
        ),
    )
    lab_line: ModelLandingLabLineFact | None = Field(
        default=None,
        description=(
            "The head this PR's newest Lab line names (OMN-26736). A PR merges only when it names the exact head; "
            "another head or none holds it as lab_line_needs_proof. Absent: decided as before, unless "
            "policy.lab_line_read_expected, which holds it as lab_line_needs_proof."
        ),
    )
    liveness: ModelLandingLivenessFacts | None = Field(
        default=None,
        description=(
            "The automation-liveness read of this head (OMN-23529): a read that names "
            "an undeclared installer source holds the head with the file named; an "
            "unreadable read holds nothing and is listed as not made. Absent: decided "
            "as before, and listed as not made when the policy expects the read."
        ),
    )
    review: ModelLandingReviewFacts | None = Field(
        default=None,
        description=(
            "The review verdicts recorded for this PR: a PR whose new_work is true "
            "merges only on a CLEAN verdict for its exact head, and any other reading "
            "of a new-work PR holds it with its own reason. Absent: decided as before, "
            "unless policy.review_read_expected, which holds it as review_unread."
        ),
    )
    reading_accepted_head: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        pattern=SHA_PATTERN,
        description=(
            "The head at which a second lane accepted every delivered binding of the ticket contract (OMN-27838). "
            "A draft gets its next step only when this is its head. Absent: no step is planned."
        ),
    )
    whole_tests: ModelLandingWholeTestsFact | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "The newest whole test run read for this PR (OMN-27838). Absent means unread: a draft then gets no "
            "step but the join a conflict forces."
        ),
    )
    binding_verdicts: tuple[ModelLandingBindingVerdictRow, ...] = Field(
        default=(),
        description=(
            "The binding verdicts recorded for this PR (OMN-20497): a binding whose newest "
            "verdict on the exact head refuses it holds the merge as binding_refused."
        ),
    )
    downstream: ModelDownstreamGateFact | None = Field(
        default=None,
        description=(
            "The downstream check of this head (OMN-26513): a PR into a repository named in "
            "policy.downstream_gate_repos merges only when the check ran on its exact head and passed in every "
            "downstream repository. Absent: decided as before, unless policy.downstream_read_expected, which "
            "holds it as downstream_unread."
        ),
    )
    gate_since: datetime | None = Field(
        default=None,
        description="When the current gate suspension began on this head.",
    )
    gate_reasons: tuple[EnumLandingGateReason, ...] = Field(
        default=(),
        description=(
            "Which gates the gate suspension stands for. A gate suspension with "
            "none is refused, and so are reasons with no gate suspension."
        ),
    )

    @model_validator(mode="after")
    def _red_needs_class(self) -> ModelLandingPrFacts:
        if self.ci is EnumLandingCi.RED and self.red_class is None:
            raise ValueError("a red head needs its red_class")
        gated = EnumLandingSuspension.GATE in self.suspensions
        if gated and not self.gate_reasons:
            raise ValueError("a gate suspension needs at least one named gate_reason")
        if self.gate_reasons and not gated:
            raise ValueError("gate_reasons without a gate suspension")
        if not set(self.open_parents) <= set(self.parents):
            raise ValueError("open_parents must be a subset of parents")
        return self


class ModelLandingCompanionFacts(BaseModel):
    """GitHub truth for one change-control companion, with its typed membership."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    head_sha: str = Field(..., pattern=SHA_PATTERN)
    state: EnumLandingPrState
    ci: EnumLandingCi
    members: tuple[ModelLandingMemberRef, ...] = Field(..., min_length=1)
    rebuild_key: str | None = Field(
        default=None,
        pattern=KEY_PATTERN,
        description="The idempotency key K the producer minted it for, if any.",
    )
    ref_updates: tuple[ModelLandingRefUpdate, ...] = ()
    rerun_runs: tuple[ModelLandingRerunRun, ...] = ()


class ModelLandingWorkerProbe(BaseModel):
    """The process table read for one lease (R7).

    ``group_alive``: a signal-0 probe of the worker's process group found a
    process. ``tagged_alive``: a scan found a process carrying the worker's
    tag anywhere, including a child that left the group with setsid.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_id: int = Field(..., ge=1)
    group_alive: bool
    tagged_alive: bool


class ModelLandingPushEvidence(BaseModel):
    """One push a worker made, as its result file reports it (R1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(..., min_length=1)
    expected_old_head: str | None = Field(default=None, pattern=SHA_PATTERN)
    new_head: str = Field(..., pattern=SHA_PATTERN)
    mode: EnumLandingPushMode


class ModelLandingWorkerResult(BaseModel):
    """One worker result file, unread until this tick."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_id: int = Field(..., ge=1)
    pr: str = Field(
        ...,
        pattern=SUBJECT_PATTERN,
        description="The PR, or the cause key, the worker was sent to.",
    )
    kind: EnumLandingResultKind
    head_sha: str | None = Field(default=None, pattern=SHA_PATTERN)
    push_evidence: tuple[ModelLandingPushEvidence, ...] = ()
    rerun_run_id: int | None = Field(default=None, ge=1)
    blocker_kind: EnumLandingExternalBlockerKind | None = None
    blocker_ref: str | None = None
    fix_ref: str | None = Field(
        default=None,
        pattern=PR_KEY_PATTERN,
        description="cause_fix_submitted: the one fix PR at the source.",
    )
    fix_head: str | None = Field(
        default=None, pattern=SHA_PATTERN, description="cause_fix_submitted: its head."
    )
    reason: str | None = Field(default=None, description="cause_not_shared: why.")
    finding_dispositions: tuple[ModelReviewFindingDispositionEntry, ...] = Field(
        default=(),
        description=(
            "How the worker answered each hostile-reviewer finding it handled; "
            "the controller publishes one disposition event per entry."
        ),
    )


class ModelLandingCauseOwner(BaseModel):
    """A live CLAIM that names a cause (never a per-PR CLAIM).

    It owns the cause whose key is ``cause``, or, with no key, the cause in
    ``repo`` that carries ``check``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(..., min_length=1)
    repo: str = Field(..., pattern=REPO_PATTERN)
    check: str | None = Field(default=None, min_length=1)
    cause: str | None = Field(default=None, pattern=CAUSE_KEY_PATTERN)

    @model_validator(mode="after")
    def _names_a_cause(self) -> ModelLandingCauseOwner:
        if self.check is None and self.cause is None:
            raise ValueError("a cause owner names the cause key or its check")
        return self


class ModelLandingBusOwner(BaseModel):
    """A member PR of a red the bus path owns (OMN-20730, plan slice S5).

    node_pr_lifecycle_orchestrator writes one durable owner claim per member PR
    when it acts on a red class. The controller reads those claims as facts and
    dispatches no worker for the PR or for the cause named by ``owner_key``, so
    one owner works a red fleet-wide.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., pattern=REPO_PATTERN)
    pr_number: int = Field(..., gt=0)
    owner_key: str = Field(..., min_length=1)


class ModelLandingCrossRepoCause(BaseModel):
    """A red check the controller has named as caused by a change in another repository.

    ``check`` is the red check's name as the PR watcher reads it; ``owner`` is the
    change, as ``repo#n``, whose merge clears it. Read from the controller's own
    earlier messages and the declared order of the change (OMN-23345): a worker
    leased on a PR that is not the cause's repository cannot push the fix.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str = Field(..., min_length=1)
    owner: str = Field(..., pattern=PR_KEY_PATTERN)


class ModelLandingCauseRelease(BaseModel):
    """A RELEASE row naming a parked cause; it ends a park that began before it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cause: str = Field(..., pattern=CAUSE_KEY_PATTERN)
    at: datetime


class ModelLandingCauseEscalation(BaseModel):
    """An operator MSG row already on the ledger for a parked cause.

    The row carries the dedupe key ``<cause key>@<parked_until>``. The ledger
    row, not the controller's state file, is the source of truth for "this park
    episode was escalated": a crash between the MSG append and the state write
    loses the state file's copy of the key and not the row (model finding LC-F3,
    omnibase_internal#144).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cause: str = Field(..., pattern=CAUSE_KEY_PATTERN)
    at: datetime
    dedupe_key: str = Field(..., min_length=1)


class ModelLandingRepoChecks(BaseModel):
    """The checks red on one repo's base head."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., pattern=REPO_PATTERN)
    checks: tuple[str, ...] = ()


class ModelLandingRepoHead(BaseModel):
    """One repo's base branch head sha."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., pattern=REPO_PATTERN)
    head_sha: str = Field(..., pattern=SHA_PATTERN)


class ModelLandingRebuildAck(BaseModel):
    """The producer accepted a delivery of key K (written after delivery)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., pattern=KEY_PATTERN)
    run_id: str = Field(..., min_length=1)


def _worker_ladder(attempts: int = 3) -> tuple[EnumLandingEngine, ...]:
    """The fix worker's rungs, from the lane routing policy's order (Sonnet; Opus only on a declared reason).

    The delegated models (the lab models and GLM) draft inside a Claude worker and Codex is a reviewer, never a lane-work
    engine (operator ruling 2026-11-05), so only the policy's Claude models are rungs here.
    """
    policy = load_policy()
    allowed = tuple(
        EnumLandingEngine(f"claude_{model}")
        for model in policy.order
        if policy.engines[model] == "claude"
        and lane_model_refusal(model, lane_kind="landing-worker") is None
    )
    # Keep the controller's existing attempt budget; the ceiling applies on each attempt.
    return (
        (*allowed, *((allowed[-1],) * max(0, attempts - len(allowed))))
        if allowed
        else ()
    )


def _diagnosis_engine() -> EnumLandingEngine:
    model = require_lane_model(requested_engine="claude", lane_kind="landing-worker")
    return EnumLandingEngine(f"claude_{model}")


class ModelLandingPolicy(BaseModel):
    """The fixed numbers the rules use. Declared, never inferred."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exhaustion_owner: ModelLandingExhaustionOwner = Field(
        default_factory=load_exhaustion_owner,
        description="Accountable human or lane after exhaustion; grants no extra attempt.",
    )

    max_workers: int = Field(default=6, ge=0, description="Concurrent workers (D5).")
    load_pause_threshold: float = Field(
        default=20.0, gt=0, description="No dispatch while load1 is above this (D5)."
    )
    exit_grace_seconds: int = Field(
        default=120, ge=0, description="After a recorded result, before the kill (R7)."
    )
    lease_seconds: int = Field(default=3600, ge=1, description="A lease's deadline.")
    max_rebuild_attempts: int = Field(default=3, ge=1, description="Per key (R2).")
    rebuild_visibility_ticks: int = Field(
        default=3,
        ge=1,
        description="A delivered key with no companion after this many ticks has failed.",
    )
    rebuild_backoff_ticks: tuple[int, ...] = Field(
        default=(1, 2), min_length=1, description="Backoff before retry n (R2)."
    )
    max_stale_refreshes: int = Field(
        default=2,
        ge=1,
        description="Update-branch refreshes per PR for stale cancelled copies.",
    )
    cause_pr_dirty_msg_seconds: int = Field(
        default=1800,
        ge=1,
        description=(
            "A shared-red cause PR whose head reads DIRTY (CONFLICTING) for longer than "
            "this raises one operator MSG for that head."
        ),
    )
    unworked_red_seconds: int = Field(
        default_factory=load_unworked_red_seconds,
        ge=1,
        description=(
            "OMN-28126: past this long red and unworked, a PR is given its worker ahead "
            "of the base update; the default is the node contract's."
        ),
    )
    update_retry_seconds: int = Field(
        default=600,
        ge=1,
        description="Backoff after an update-branch 422 no-new-commits response.",
    )
    liveness_read_expected: bool = Field(
        default=False,
        description=(
            "OMN-23529: the snapshot step runs the liveness read for every PR, so a PR "
            "with no liveness fact is listed as a read not made (it is never held)."
        ),
    )
    review_read_expected: bool = Field(
        default=False,
        description=(
            "The controller sends the review fact for every PR, so a PR with none is "
            "held as review_unread (it is never merged unread)."
        ),
    )
    review_status_read_expected: bool = Field(
        default=True,
        description=(
            "A new-work PR whose review fact carries no statuses (statuses None: none were read) is held as "
            "review_status_unread: it is never merged unread. True by default, so a tick whose facts source "
            "does not read the fable-review-gate statuses holds every new-work head instead of merging it; set "
            "False only for a facts source that is known to read none."
        ),
    )
    whole_repo_invariant_tests: tuple[str, ...] = Field(
        default=("tests/test_handler_routing_boot_resolvable.py",),
        description=(
            "OMN-21877: whole-repo invariant tests the merged-tree check always runs, whatever either side selects."
        ),
    )
    merged_tree_read_expected: bool = Field(
        default=False,
        description=(
            "OMN-21877: the snapshot step reads the merged-tree fact of every PR, so a PR with none is held as "
            "merged_tree_unread. False until the snapshot reads the fact."
        ),
    )
    downstream_gate_repos: tuple[str, ...] = Field(
        default=("omnibase_core", "omnibase_spi"),
        description=(
            "OMN-26513: the repositories other repositories install. A PR into one merges only on a pass of "
            "the downstream check on its exact head."
        ),
    )
    downstream_read_expected: bool = Field(
        default=False,
        description=(
            "OMN-26513: the snapshot step runs the downstream check for every PR into a downstream_gate_repos "
            "repository, so such a PR with no downstream fact is held as downstream_unread. False until the "
            "snapshot reads the fact, so no core or spi PR is held for a read nobody makes."
        ),
    )
    lab_line_read_expected: bool = Field(
        default=False,
        description=(
            "OMN-26736: the snapshot step reads the newest Lab line of every PR, so a PR with no lab_line fact is "
            "held as lab_line_needs_proof. False until the snapshot reads the fact, so no PR is held for a read "
            "nobody makes."
        ),
    )
    lab_check_wait_seconds: int = Field(
        default=900,
        ge=1,
        description=(
            "J8: how long a lab-bound check may take to post after its dispatch; a "
            "check not posted inside it is pending, past it missing."
        ),
    )
    external_blocker_kinds: tuple[str, ...] = Field(
        default=(
            "upstream_open",
            "operator_decision",
            "production_gate",
            "collaborator",
            "hold_row",
        ),
        description=(
            "The blocker kinds a worker may judge that hold a PR from a worker while the ref stands "
            "(the controller's KNOWN_EXTERNAL_KINDS, OMN-22921). The snapshot step fills it from its overlay."
        ),
    )
    external_blocker_unbounded_kinds: tuple[str, ...] = Field(
        default=("upstream_open",),
        description="The kinds that hold with no time bound while the ref is open (UNBOUNDED_KINDS).",
    )
    external_gate_hours: float = Field(
        default=1.0,
        gt=0,
        description="How long any other judged kind holds a PR from a worker (WORKER_GATE_HOURS).",
    )
    stale_gate_seconds: int = Field(
        default=600,
        ge=0,
        description=(
            "A gate whose premise is a red head, on a green, CLEAN head, holds "
            "nothing once older than this (two 300 s controller ticks)."
        ),
    )
    engine_ladder: tuple[EnumLandingEngine, ...] = Field(
        default_factory=_worker_ladder,
        min_length=1,
    )
    cluster_min_members: int = Field(
        default=3, ge=2, description="PRs sharing one (check, signature) to cluster."
    )
    cluster_min_members_floor: int = Field(
        default=2, ge=2, description="The same, in a repo under its landing floor."
    )
    wait_stall_minutes: int = Field(
        default=60, ge=0, description="A gate older than this joins clusters."
    )
    cluster_absorb_ratio: float = Field(
        default=0.8,
        gt=0,
        le=1,
        description="A cluster this much inside a chosen cause is absorbed into it.",
    )
    cluster_excluded_checks: tuple[str, ...] = Field(
        default=(
            "CI Summary",
            "Hostile Reviewer (adversarial gate)",
            "Hostile Review Gate",
            "Repo Evidence Dependency",
        ),
        description=(
            "Follower checks and the reviewer pool: never clustered. Also holds "
            "the checks that only mirror another check's verdict."
        ),
    )
    max_cause_workers: int = Field(default=4, ge=0, description="Fleet-wide.")
    max_cause_workers_per_repo: int = Field(default=2, ge=0)
    max_workers_per_repo: int = Field(
        default=6, ge=0, description="Workers of any kind in one repo."
    )
    cause_attempt_budget: int = Field(
        default=2, ge=1, description="Attempts per cause per park episode."
    )
    cause_spawn_failure_budget: int = Field(
        default=3, ge=1, description="Exits with no result that park the cause."
    )
    cause_spawn_failure_seconds: int = Field(
        default=600,
        ge=0,
        description="An exit with no result this soon after dispatch is not an attempt.",
    )
    cause_lease_seconds: int = Field(default=5400, ge=1)
    cause_park_hours: int = Field(default=12, ge=1)
    cause_diagnosis_engine: EnumLandingEngine = Field(
        default_factory=_diagnosis_engine,
        description=(
            "The engine of the one attempt after the budget is spent, with a "
            "diagnosis brief, before the cause parks."
        ),
    )
    cause_engine_ladder: tuple[EnumLandingEngine, ...] = Field(
        default_factory=lambda: _worker_ladder(2),
        min_length=1,
    )


class ModelLandingFacts(BaseModel):
    """Everything one tick's decision reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tick: int = Field(
        ..., ge=1, description="This tick's number; one more than the last."
    )
    observed_at: datetime
    policy: ModelLandingPolicy = Field(default_factory=ModelLandingPolicy)
    state: ModelLandingControllerState = Field(
        default_factory=ModelLandingControllerState
    )
    prs: tuple[ModelLandingPrFacts, ...] = ()
    update_no_new_commits: tuple[ModelLandingUpdateNoNewCommits, ...] = ()
    shared_check_verdicts: tuple[ModelLandingSharedCheckVerdict, ...] = ()
    companions: tuple[ModelLandingCompanionFacts, ...] = ()
    probes: tuple[ModelLandingWorkerProbe, ...] = ()
    results: tuple[ModelLandingWorkerResult, ...] = ()
    rebuild_acks: tuple[ModelLandingRebuildAck, ...] = ()
    producer_failures: tuple[str, ...] = Field(
        default=(), description="Keys whose producer run concluded in failure."
    )
    producer_release: str = Field(
        default="", description="The producer's installed release."
    )
    drain_requested: tuple[str, ...] = Field(
        default=(), description="Repos the operator started handing over."
    )
    load1: float = Field(default=0.0, ge=0)
    available_engines: tuple[EnumLandingEngine, ...] = (
        EnumLandingEngine.CLAUDE_SONNET,
        EnumLandingEngine.CLAUDE_OPUS,
    )
    fixer_hold: tuple[str, ...] = Field(
        default=(),
        description=(
            "Repos under a fixer HOLD row, or 'all': no worker is dispatched "
            "there and every live lease there is revoked."
        ),
    )
    fixer_hold_released_prs: tuple[str, ...] = Field(
        default=(),
        description=(
            "owner/repo#n lifted out of a fixer HOLD by a scoped RELEASE: only these "
            "PRs dispatch inside a held repo; the rest of the repo stays held."
        ),
    )
    floor_breached_repos: tuple[str, ...] = Field(
        default=(), description="Repos under their landing floor (the floor alarm)."
    )
    cause_owners: tuple[ModelLandingCauseOwner, ...] = ()
    bus_owners: tuple[ModelLandingBusOwner, ...] = Field(
        default=(),
        description=(
            "Live owner claims of the red-CI bus path, one per member PR: no worker "
            "is dispatched to such a PR, nor to the cause its owner key names."
        ),
    )
    cross_repo_causes: tuple[ModelLandingCrossRepoCause, ...] = Field(
        default=(),
        description=(
            "Red checks already named as caused by an open change in another "
            "repository: a PR red only on these gets no worker (OMN-23345)."
        ),
    )
    cause_releases: tuple[ModelLandingCauseRelease, ...] = ()
    cause_escalations: tuple[ModelLandingCauseEscalation, ...] = Field(
        default=(),
        description=(
            "Operator MSG rows already on the ledger for a parked cause (LC-F3): "
            "a park whose episode a row covers emits no second escalation."
        ),
    )
    base_red_checks: tuple[ModelLandingRepoChecks, ...] = Field(
        default=(), description="Checks red on each repo's base head."
    )
    base_required_checks: tuple[ModelLandingRepoChecks, ...] = Field(
        default=(),
        description=(
            "The required status contexts of each repo's base branch (RULING "
            "2026-11-20T14:09:54Z: the controller decides on required contexts only). "
            "When a repo is listed, a red head counts only its required reds and the "
            "reds the base head also fails; a repo not listed counts every red, as "
            "before."
        ),
    )
    base_green_checks: tuple[ModelLandingRepoChecks, ...] = Field(
        default=(),
        description=(
            "Checks whose newest copy at each repo's newest base head "
            "(``base_heads``) is green. A red head whose every fixable red check "
            "is listed here, and which lacks that base head, is red from an older "
            "base: its branch is updated, never a worker sent. A repo missing "
            "here is unread, never green."
        ),
    )
    base_heads: tuple[ModelLandingRepoHead, ...] = Field(
        default=(),
        description=(
            "Each repo's base branch head sha, as read this tick. A parked cause "
            "is retried when its repo's head differs from the one it parked on; "
            "a repo missing here is unread, never moved."
        ),
    )

    @model_validator(mode="after")
    def _keys_unique(self) -> ModelLandingFacts:
        prs = [p.pr for p in self.prs]
        comps = [c.pr for c in self.companions]
        if len(set(prs)) != len(prs) or len(set(comps)) != len(comps):
            raise ValueError("each PR and companion appears once")
        if set(prs) & set(comps):
            raise ValueError("a companion is listed under companions only")
        if self.tick <= self.state.last_tick:
            raise ValueError("tick must be later than the state's last tick")
        for repo in self.drain_requested:
            if not _is_repo(repo):
                raise ValueError(f"drain_requested entry {repo!r} is not owner/name")
        for repo in self.floor_breached_repos:
            if not _is_repo(repo):
                raise ValueError(
                    f"floor_breached_repos entry {repo!r} is not owner/name"
                )
        for scope in self.fixer_hold:
            if scope != FIXER_HOLD_ALL and not _is_repo(scope):
                raise ValueError(f"fixer_hold entry {scope!r} is not owner/name or all")
        return self


def _is_repo(value: str) -> bool:
    return re.fullmatch(REPO_PATTERN, value) is not None


__all__: list[str] = [
    "FIXER_HOLD_ALL",
    "ModelLandingBlockerRef",
    "ModelLandingBusOwner",
    "ModelLandingCauseOwner",
    "ModelLandingCauseRelease",
    "ModelLandingCompanionFacts",
    "ModelLandingCrossRepoCause",
    "ModelLandingFacts",
    "ModelLandingPolicy",
    "ModelLandingPrFacts",
    "ModelLandingPushEvidence",
    "ModelLandingRebuildAck",
    "ModelLandingRefUpdate",
    "ModelLandingRepoChecks",
    "ModelLandingRepoHead",
    "ModelLandingRerunRun",
    "ModelLandingSharedCheckVerdict",
    "ModelLandingUpdateNoNewCommits",
    "ModelLandingWorkerProbe",
    "ModelLandingWorkerResult",
]
