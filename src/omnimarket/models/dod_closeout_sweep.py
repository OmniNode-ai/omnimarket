# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result for the DoD closeout sweep decisions (OMN-20675)."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from omnimarket.models.closeout_scope_overlay import (
    ModelCloseoutScopeOverlay,
)
from omnimarket.models.closer_guard_facts import ModelCloserGuardFacts
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelProofCloseRequest,
)

UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CLOCK_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# A ledger stamp is zero-padded; strptime alone would also take 2026-10-6T3:0:0Z.
STAMP_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class EnumCloseoutDecisionKind(StrEnum):
    PRECHECK = "precheck"
    RESOLVE_SPRINT = "resolve_sprint"
    PLAN_SCOPE = "plan_scope"
    FLIP_DECISION = "flip_decision"
    REPORT = "report"
    REFUSE_BINDING = "refuse_binding"
    CHECK_IDENTITIES = "check_identities"
    SELECT_CANDIDATES = "select_candidates"
    SCOPE_BUNDLE = "scope_bundle"
    DECIDE_TICKET = "decide_ticket"
    COMPLETION = "completion"
    GROUND_STATE = "ground_state"
    PR_ROWS = "pr_rows"


class EnumPrecheckVerdict(StrEnum):
    ALREADY_DELIVERED = "already-delivered"
    PEER_OWNED = "peer-owned"
    RUN = "run"


class EnumCloseoutAction(StrEnum):
    FLIPPED_DONE = "flipped-done"
    HELD_GAP = "held-gap"
    HELD_MERGED_UNRELEASED = "held-merged-unreleased"
    HELD_EXTERNAL = "held-external"
    CORRECTED_STATE = "corrected-state"
    NO_CHANGE = "no-change"


class EnumReleasedState(StrEnum):
    """What the released check said about the merges a ticket cites."""

    RELEASED = "released"
    MERGED_UNRELEASED = "merged-unreleased"
    INDETERMINATE = "indeterminate"
    NOT_APPLICABLE = "not-applicable"


class EnumCloserHealth(StrEnum):
    """The closer's health on the morning report at the requested zero-flip threshold."""

    GREEN = "GREEN"
    RED = "RED"
    UNKNOWN = "UNKNOWN"


class EnumTicketDecision(StrEnum):
    """What the closer does with one adjudicated ticket."""

    DONE = "done"
    OPEN = "open"


def _text_or_none(value: object) -> object:
    """A check field the binder filled with anything but text names nothing."""
    return value if isinstance(value, str) else None


OptionalText = Annotated[str | None, BeforeValidator(_text_or_none)]


class ModelBindingCheck(BaseModel):
    """The check the binder proposed for one criterion, as the binder returned it.

    A field of the wrong type reads as absent, as the closer reads it. Fields the closer
    does not judge (the binder's own run, what would falsify the check) are ignored.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    label: OptionalText = None
    kind: OptionalText = None
    expect: OptionalText = None
    selector: OptionalText = None
    repo: OptionalText = None
    ref: OptionalText = None
    command: OptionalText = None
    cwd: OptionalText = None
    host: OptionalText = None


class ModelAcceptanceState(BaseModel):
    """One acceptance criterion after the bind, the script vetting and the accept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    proposed: bool = False
    refused: str = ""
    # The default branch of the refused check's repository, so the open comment names it.
    refused_branch: str = ""
    accepted: bool = False
    reason: str = ""
    amendment: str = ""
    proposed_by: str = ""
    accepted_by: str = ""


class ModelUnmetCriterion(BaseModel):
    """One criterion that keeps a ticket open, with the text amendment it needs if any."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    reason: str
    amendment: str = ""


class ModelBoxTick(BaseModel):
    """One acceptance box the closer ticks, with the verified checks that bind its criterion."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    line: str
    evidence_ids: list[str]


class ModelRotationRecord(BaseModel):
    """One candidate ticket as the caller read it; its text hashes come from text_state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    last_closeout_comment_at: str = ""


class ModelRunUnmet(BaseModel):
    """One unmet criterion of an open ticket, as the run summary carries it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    label: str = ""
    reason: str


class ModelRunOpenTicket(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str = ""
    unmet: list[ModelRunUnmet]


class ModelRunRefusedBinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    refused: str


class ModelRunFlipRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str = ""
    detail: str = ""


class ModelRunSummary(BaseModel):
    """The closer's run summary, passed verbatim: fields completion does not count are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    run_key: str = Field(pattern=r"^[^\s|]+$", description="One ledger token.")
    selected: list[str]
    flipped: list[str]
    open: list[ModelRunOpenTicket]
    refused_bindings: list[ModelRunRefusedBinding]
    flip_refused: list[ModelRunFlipRefusal] = Field(default_factory=list)
    held_for_amendment: list[str]
    deferred_count: int = Field(ge=0)
    # OMN-20718: a dry run flips nothing by design and reads no zero-flip; the candidate sources
    # name the tickets the run enumerated and where each came from ("merged" = a merged PR).
    apply: bool = True
    candidate_sources: dict[str, list[str]] = Field(default_factory=dict)


class ModelDodCloseoutZeroFlipAlert(BaseModel):
    """OMN-21146: the zero-flip alert, carried on the node's terminal event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    run_key: str = Field(pattern=r"^[^\s|]+$", description="One ledger token.")
    zero_flip_streak: int = Field(ge=1)
    threshold_runs: int = Field(ge=1)
    deferred_count: int = Field(ge=1)
    top_deferral_reason: str
    observed_at: str


class ModelDodCloseoutZeroFlipReading(BaseModel):
    """OMN-20718: a run that closed zero tickets, read as a working closer, never a failed run.

    ``exit_code`` is always 0: the closer's own exit reports whether it ran, and the staleness
    alarm reports whether it stopped running. ``reason_counts`` counts why the run's tickets
    were not flipped (refused bindings and unmet criteria by class, refused done-flips, tickets
    held for an amendment, tickets behind the candidate budget).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    run_key: str = Field(pattern=r"^[^\s|]+$", description="One ledger token.")
    observed_at: str
    exit_code: Literal[0] = 0
    candidate_count: int = Field(
        ge=0, description="Tickets In Review with a merged PR."
    )
    selected_count: int = Field(ge=0)
    open_count: int = Field(ge=0)
    held_count: int = Field(ge=0)
    deferred_count: int = Field(ge=0)
    reason_counts: dict[str, int]
    top_reason: str
    unmet_count: int = Field(default=0, ge=0, description="Criteria judged unmet.")
    not_run_count: int = Field(default=0, ge=0, description="Criteria never judged.")
    one_short: list[str] = Field(
        default_factory=list,
        description="Open tickets that one criterion alone keeps open, by id.",
    )


class ModelSprintProject(BaseModel):
    """One Linear project as the caller listed it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, description="Short identifier, not the uuid.")
    uuid: str = Field(min_length=1)
    name: str
    start_date: str | None = None
    target_date: str | None = None
    completed_at: str | None = None


class ModelScopeTicket(BaseModel):
    """One started ticket with the facts the caller read for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    title: str = ""
    state_type: str = Field(min_length=1)
    state_name: str = ""
    assignee: str | None = None
    external: bool = False
    has_children: bool = False
    fenced: bool = False
    fence_reason: str = ""
    occ_contract: bool = False
    merged_pr_count: int = Field(default=0, ge=0)


class ModelScopeCounts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enumerated: int
    in_progress: int
    in_review: int
    fenced: int
    parents: int
    external: int
    no_contract_no_merged_pr: int
    occ_contract_present: int
    candidates: int
    candidates_with_occ_contract: int


class ModelNonCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    why_not: str


class ModelTicketResult(BaseModel):
    """One ticket's disposition as a verify chunk reported it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    action: EnumCloseoutAction
    verdict: str = ""
    evidence: str = ""
    product_pr: str = ""
    merge_sha: str = ""
    receipt: str = ""
    unmet_check: str = ""
    primary_blocker: str = ""
    tooling_blockers: list[str] = Field(default_factory=list)
    behavior_proving_count: int | None = Field(default=None, ge=0)
    predicate_met: bool | None = None
    repo: str = ""
    tag_lookup: str = ""
    index_read: str = ""
    release_ticket: str = ""


class ModelChunkResult(BaseModel):
    """One chunk: the tickets it was given, its verify results and its audit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk: int = Field(ge=0)
    tickets: list[str] = Field(min_length=1)
    dropped: bool = False
    results: list[ModelTicketResult] = Field(default_factory=list)
    audited: bool = False
    reverted: list[str] = Field(default_factory=list)
    audit_notes: str = ""


class ModelHistogramRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check_class: str
    count: int


class ModelCloseoutCounts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enumerated: int
    candidates: int
    flipped: int
    held: int
    merged_unreleased: int
    corrected: int
    reverted: int
    fenced: int
    parents: int
    external: int


class ModelDodCloseoutDecisionRequest(BaseModel):
    """One decision of the closeout sweep; the caller performs every read and passes what it saw."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumCloseoutDecisionKind
    date: str
    # precheck
    force: bool = False
    clock_utc: str | None = None
    ledger_rows: list[str] | None = None
    report_text: str | None = None
    report_commit_sha: str = ""
    report_dirty: bool = False
    # resolve_sprint
    project_override: str = ""
    projects: list[ModelSprintProject] | None = None
    # plan_scope
    project_id: str | None = None
    tickets: list[ModelScopeTicket] | None = None
    chunk_size: int = Field(default=5, ge=1)
    # flip_decision
    ticket_id: str | None = Field(default=None, min_length=1)
    total_checks: int | None = Field(default=None, ge=0)
    verified_count: int = Field(default=0, ge=0)
    failed_count: int = Field(default=0, ge=0)
    non_probative_count: int = Field(default=0, ge=0)
    behavior_proving_count: int = Field(default=0, ge=0)
    criteria: list[str] = Field(default_factory=list)
    bound_criteria: list[str] = Field(default_factory=list)
    prior_reversal: bool = False
    outcome_changed_since_reversal: bool = False
    all_prs_merged: bool | None = None
    # flip_decision (OMN-22334): the facts the runtime-proof conjunct reads; absent holds.
    runtime_proof: ModelProofCloseRequest | None = None
    released: EnumReleasedState = EnumReleasedState.NOT_APPLICABLE
    # flip_decision and decide_ticket (OMN-28270): the facts the carried refusals read;
    # absent, or any one fact unread, holds.
    guard_facts: ModelCloserGuardFacts | None = None
    # report
    project_name: str = ""
    scope_counts: ModelScopeCounts | None = None
    chunk_results: list[ModelChunkResult] | None = None
    apply: bool = True
    plan_comparison: str = ""
    not_done: str = ""
    friction: str = "none"
    released_probe_run: bool = True
    released_positive_control: str = ""
    # refuse_binding (scope_overlay, shared with scope_bundle and pr_rows, names each
    # repository's default branch; absent loads this node's overlay.yaml)
    check: ModelBindingCheck | None = None
    criterion_label: str = ""
    # check_identities
    proposed_by: str = ""
    accepted_by: str = ""
    # decide_ticket (ticket_id is shared with flip_decision)
    acs: list[ModelAcceptanceState] | None = None
    dod_verify_receipt: str | None = None
    criteria_note: str = ""
    criteria_amendment: str = ""
    run_key: str = ""
    text_sha: str = ""
    # decide_ticket (OMN-20521): the signature of the refusal already commented on the ticket.
    prior_signature: str = ""
    description: str | None = None
    verified_head: str = ""
    # select_candidates (chunk_size is shared with plan_scope)
    records: list[ModelRotationRecord] | None = None
    text_state: str = ""
    max_candidates: int | None = Field(default=None, ge=1)
    # scope_bundle (max_candidates is shared with select_candidates): the rows the sweep
    # enumerated, the PR state and text state read for them, and (optional) which of them have
    # a contract on a default branch. Rows pass through to the bundle unchanged.
    scope_candidates: list[dict[str, JsonValue]] | None = None
    scope_pr_state: list[dict[str, JsonValue]] | None = None
    scope_text_state: list[dict[str, JsonValue]] | None = None
    scope_contract_state: list[dict[str, JsonValue]] | None = None
    scope_overlay: ModelCloseoutScopeOverlay | None = None
    # scope_bundle (OMN-23282): what the closer recorded of each ticket's last selection
    # ({id: {examined_at, key, streak}}), and the instant this selection is made, from which the
    # result's scope_examined_next is the memory after it. Absent: nothing was recorded and
    # nothing is returned to record.
    scope_examined: dict[str, dict[str, JsonValue]] | None = None
    scope_now: str | None = None
    # scope_bundle (OMN-20521): the refusals the previous run reached, {id, signature} each,
    # recorded in the memory against the state they were made at so an unchanged one is skipped.
    scope_refusals: list[dict[str, JsonValue]] | None = None
    # pr_rows (scope_overlay is shared with scope_bundle): the tickets to report on, the squash
    # merge subjects read from each overlay repository's default branch (a repository the caller
    # could not read is absent, never empty), and the PR watcher's state (absent when it could
    # not be read, with pr_watcher_error saying why).
    pr_tickets: list[str] | None = None
    pr_subjects: dict[str, list[str]] | None = None
    pr_watcher_state: dict[str, JsonValue] | None = None
    pr_watcher_error: str = ""
    # decide_ticket: the detail the verify command printed with outcome could_not_run.
    verify_detail: str = ""
    # completion (clock_utc is the completion stamp, ledger_rows the history; both shared
    # with precheck)
    run_summary: ModelRunSummary | None = None
    report_ref: str = ""
    zero_flip_threshold_runs: int = Field(
        default=3,
        ge=1,
        description="completion, ground_state: N, the consecutive zero-flip runs that raise the FRICTION row, the RED health and (while tickets are deferred) the zero-flip alert; declared in contract.yaml inputs (OMN-21146).",
    )

    @model_validator(mode="after")
    def validate_fields_for_kind(self) -> Self:
        kind = self.kind
        if not DATE_PATTERN.match(self.date):
            raise ValueError(f"date must be YYYY-MM-DD, got {self.date!r}")
        required: dict[EnumCloseoutDecisionKind, tuple[str, ...]] = {
            EnumCloseoutDecisionKind.PRECHECK: ("clock_utc", "ledger_rows"),
            EnumCloseoutDecisionKind.RESOLVE_SPRINT: ("projects",),
            EnumCloseoutDecisionKind.PLAN_SCOPE: ("project_id", "tickets"),
            EnumCloseoutDecisionKind.FLIP_DECISION: (
                "ticket_id",
                "total_checks",
                "all_prs_merged",
            ),
            EnumCloseoutDecisionKind.REPORT: (
                "project_id",
                "scope_counts",
                "chunk_results",
            ),
            EnumCloseoutDecisionKind.REFUSE_BINDING: (),
            EnumCloseoutDecisionKind.CHECK_IDENTITIES: (),
            EnumCloseoutDecisionKind.SELECT_CANDIDATES: ("records", "max_candidates"),
            EnumCloseoutDecisionKind.SCOPE_BUNDLE: (
                "scope_candidates",
                "scope_pr_state",
                "scope_text_state",
                "max_candidates",
            ),
            EnumCloseoutDecisionKind.DECIDE_TICKET: ("ticket_id", "acs"),
            EnumCloseoutDecisionKind.COMPLETION: (
                "clock_utc",
                "ledger_rows",
                "run_summary",
            ),
            EnumCloseoutDecisionKind.GROUND_STATE: ("ledger_rows",),
            EnumCloseoutDecisionKind.PR_ROWS: ("pr_tickets", "pr_subjects"),
        }
        optional: dict[EnumCloseoutDecisionKind, tuple[str, ...]] = {
            EnumCloseoutDecisionKind.PRECHECK: (
                "force",
                "report_text",
                "report_commit_sha",
                "report_dirty",
            ),
            EnumCloseoutDecisionKind.RESOLVE_SPRINT: ("project_override",),
            EnumCloseoutDecisionKind.PLAN_SCOPE: ("chunk_size",),
            EnumCloseoutDecisionKind.FLIP_DECISION: (
                "verified_count",
                "failed_count",
                "non_probative_count",
                "behavior_proving_count",
                "criteria",
                "bound_criteria",
                "prior_reversal",
                "outcome_changed_since_reversal",
                "released",
                "runtime_proof",
                "guard_facts",
            ),
            EnumCloseoutDecisionKind.REPORT: (
                "project_name",
                "apply",
                "plan_comparison",
                "not_done",
                "friction",
                "released_probe_run",
                "released_positive_control",
            ),
            EnumCloseoutDecisionKind.REFUSE_BINDING: (
                "check",
                "criterion_label",
                "scope_overlay",
            ),
            EnumCloseoutDecisionKind.CHECK_IDENTITIES: ("proposed_by", "accepted_by"),
            EnumCloseoutDecisionKind.SELECT_CANDIDATES: ("chunk_size", "text_state"),
            EnumCloseoutDecisionKind.SCOPE_BUNDLE: (
                "scope_contract_state",
                "scope_overlay",
                "scope_examined",
                "scope_now",
                "scope_refusals",
            ),
            EnumCloseoutDecisionKind.DECIDE_TICKET: (
                "dod_verify_receipt",
                "criteria_note",
                "criteria_amendment",
                "run_key",
                "text_sha",
                "prior_signature",
                "description",
                "verified_head",
                "verify_detail",
                "guard_facts",
            ),
            EnumCloseoutDecisionKind.COMPLETION: (
                "report_ref",
                "zero_flip_threshold_runs",
            ),
            EnumCloseoutDecisionKind.GROUND_STATE: ("zero_flip_threshold_runs",),
            EnumCloseoutDecisionKind.PR_ROWS: (
                "pr_watcher_state",
                "pr_watcher_error",
                "scope_overlay",
            ),
        }
        for field in required[kind]:
            if getattr(self, field) is None:
                raise ValueError(f"{kind.value} requires {field}")
        owned = {
            name for names in (*required.values(), *optional.values()) for name in names
        }
        allowed = set(required[kind]) | set(optional[kind])
        defaults = type(self).model_fields
        for field in sorted(owned - allowed):
            if getattr(self, field) != defaults[field].get_default(
                call_default_factory=True
            ):
                raise ValueError(f"{kind.value} does not take {field}")
        if kind in (
            EnumCloseoutDecisionKind.PRECHECK,
            EnumCloseoutDecisionKind.COMPLETION,
        ):
            assert self.clock_utc is not None
            try:
                datetime.strptime(self.clock_utc, CLOCK_FORMAT)
            except ValueError as exc:
                raise ValueError(
                    f"clock_utc must be {CLOCK_FORMAT}, got {self.clock_utc!r}"
                ) from exc
            if kind is EnumCloseoutDecisionKind.COMPLETION and not STAMP_PATTERN.match(
                self.clock_utc
            ):
                raise ValueError(
                    f"clock_utc must be a zero-padded ledger stamp, got {self.clock_utc!r}"
                )
        if kind is EnumCloseoutDecisionKind.REPORT:
            if "|" in self.friction or "\n" in self.friction:
                raise ValueError("friction is one ledger cell: no pipe and no newline")
            assert self.chunk_results is not None
            result_ids = [r.id for c in self.chunk_results for r in c.results]
            if len(set(result_ids)) != len(result_ids):
                raise ValueError("report got a ticket in more than one result")
            chunk_numbers = [c.chunk for c in self.chunk_results]
            if len(set(chunk_numbers)) != len(chunk_numbers):
                raise ValueError("report got a chunk number twice")
        return self


class ModelDodCloseoutDecisionResult(BaseModel):
    """What to do next; no field is set that the kind did not decide."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumCloseoutDecisionKind
    # precheck
    verdict: EnumPrecheckVerdict | None = None
    evidence: str | None = None
    reason: str | None = None
    report_lines: int | None = None
    checks_failed: list[str] | None = None
    # resolve_sprint
    resolved: bool | None = None
    project_id: str | None = None
    project_name: str | None = None
    residuals: list[str] | None = None
    # plan_scope
    counts: ModelScopeCounts | None = None
    candidates: list[str] | None = None
    chunks: list[list[str]] | None = None
    non_candidates: list[ModelNonCandidate] | None = None
    overlaps: list[str] | None = None
    verified_nothing: bool | None = None
    # flip_decision
    action: EnumCloseoutAction | None = None
    predicate_met: bool | None = None
    unmet: list[str] | None = None
    primary_blocker: str | None = None
    unbound_criteria: list[str] | None = None
    # report
    report_path: str | None = None
    report_text: str | None = None
    closeout_counts: ModelCloseoutCounts | None = None
    primary_histogram: list[ModelHistogramRow] | None = None
    tooling_histogram: list[ModelHistogramRow] | None = None
    behavior_proving_positive: int | None = None
    predicate_satisfied: int | None = None
    dropped_chunks: list[int] | None = None
    unadjudicated_tickets: list[str] | None = None
    terminal_cells: list[str] | None = None
    # resolve_sprint (the sprint before the live one)
    previous_project_id: str | None = None
    previous_project_name: str | None = None
    # refuse_binding
    refused: bool | None = None
    refusal_class: str | None = None
    refused_branch: str | None = None
    # check_identities
    same_actor: bool | None = None
    # select_candidates (chunks is shared with plan_scope)
    selected: list[str] | None = None
    deferred: list[str] | None = None
    held: list[str] | None = None
    # scope_bundle
    scope_bundle: dict[str, JsonValue] | None = None
    scope_examined_next: dict[str, dict[str, JsonValue]] | None = None
    # pr_rows
    pr_rows: list[dict[str, JsonValue]] | None = None
    unread_repositories: list[str] | None = None
    # decide_ticket
    decision: EnumTicketDecision | None = None
    ticket_unmet: list[ModelUnmetCriterion] | None = None
    needs_amendment: bool | None = None
    signature: str | None = None
    comment_text: str | None = None
    comment_due: bool | None = None
    ticked_description: str | None = None
    box_ticks: list[ModelBoxTick] | None = None
    tick_comment: str | None = None
    # completion and ground_state
    completion_rows: list[str] | None = None
    zero_flip_alert: ModelDodCloseoutZeroFlipAlert | None = None
    zero_flip_reading: ModelDodCloseoutZeroFlipReading | None = None
    zero_flip_streak: int | None = None
    read_failure: bool | None = None
    top_deferral_reason: str | None = None
    health: EnumCloserHealth | None = None
    ground_state_row: str | None = None
