# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts in and per-arm outcomes out of node_rsd_arm_outcomes_compute (OMN-28005).

RULING 2026-12-20T23:26:29Z: new work runs the RSD process, with a deterministic holdout of one ticket in
five that runs the current process, and the outcomes are measured per arm. Every source (the ledger rows, the PR
watcher's facts, the delegation receipts, the reopen reads) arrives in the request with its read time and basis;
a source nobody read prints ``unread`` and is never read as zero.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_closing_cause import (
    EnumClosingCauseState,
)


class EnumRsdArm(StrEnum):
    """The groups a ticket falls into. ``baseline`` is the current process before the adoption; ``unassigned`` is a ticket first
    claimed after the adoption with no arm cell (an assignment gap, never silently put in an arm)."""

    BASELINE = "baseline"
    RSD = "rsd"
    CONTROL = "control"


class EnumComparisonState(StrEnum):
    UNREAD = "unread"
    UNKNOWN_FACTS = "unknown-facts"
    NOT_INSTALLED = "not-installed"
    BEFORE_READING = "before-reading"
    ROWS_TOO_SHORT = "rows-too-short"
    SOURCE_NOT_AS_OF = "source-not-as-of"
    OPEN_LANES = "open-lanes"
    NO_LANE_HOURS = "no-lane-hours"
    CONTROL_CONTAMINATED = "control-contaminated"
    TREATMENT_UNDELIVERED = "treatment-undelivered"
    UNASSIGNED_SHARE = "unassigned-share"
    INSUFFICIENT_N = "insufficient-n"
    REPORTABLE = "reportable"


class ModelRsdArmOutcomesConfig(BaseModel):
    """The ``config.rsd_arm`` block of the contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    adoption_at: AwareDatetime
    baseline_days: int = Field(ge=1)
    holdout_modulus: int = Field(ge=2)
    reopen_window_days: int = Field(ge=1)
    maturity_days: int = Field(ge=1)
    intake_end: AwareDatetime
    installed_at: AwareDatetime | None = None
    reading_at: AwareDatetime
    max_unassigned_share: float = Field(ge=0, le=1)
    max_unknown_share: float = Field(ge=0, le=1)
    max_open_lane_share: float = Field(ge=0, le=1)
    source_skew_hours: float = Field(gt=0)
    max_control_contaminated_share: float = Field(ge=0, le=1)
    max_rsd_undelivered_share: float = Field(ge=0, le=1)
    history_margin_days: int = Field(ge=0)
    history_min_rows_per_day: int = Field(ge=1)
    # A day of a --ledger-since read is kept on the host once it ended this many days before the read (adapters.history_cache).
    history_cache_settle_days: int = Field(default=2, ge=1)
    # The days the store is asked for at a time while it fills the cache: a read that ends on a part keeps the parts before it.
    history_cache_part_days: int = Field(default=7, ge=1)
    min_tickets_per_arm: int = Field(ge=1)
    standing_tickets: tuple[str, ...] = ()
    rollout_tickets: tuple[str, ...] = ()
    handoff_recipient: str = Field(min_length=1)
    blocked_listed: int = Field(ge=0)
    version_min_ready_prs: int = Field(ge=1)
    version_min_share_drop_points: float = Field(ge=0, le=100)
    version_max_minutes_rise_share: float = Field(ge=0)
    version_return_window_hours: float = Field(gt=0)


class _ModelSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    read_at: AwareDatetime
    basis: str = Field(min_length=1)


class ModelRowsSource(_ModelSource):
    """The ledger rows (one line each, as the ledger prints them) and the earliest instant the read covers."""

    covers_from: AwareDatetime
    rows: tuple[str, ...] = ()


class ModelPrFact(BaseModel):
    """One pull request as the PR watcher reads it, joined to its tickets by the title."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(min_length=1)
    number: int = Field(ge=1)
    tickets: tuple[str, ...]
    merged_at: AwareDatetime | None = None
    required_green_at_merge: bool | None = None
    reds_after_handoff: int | None = Field(default=None, ge=0)


class ModelPrSource(_ModelSource):
    """Pull requests as read. ``covers_from`` is the earliest merge the source holds: a ticket merged before it reads as not merged."""

    covers_from: AwareDatetime | None = None
    pull_requests: tuple[ModelPrFact, ...] = ()


class ModelReceiptFact(BaseModel):
    """One delegation receipt's usage. ``cost_usd`` None is a usage nobody metered, never zero."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str = Field(min_length=1)
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)


class ModelReceiptSource(_ModelSource):
    receipts: tuple[ModelReceiptFact, ...] = ()


class ModelReopenFact(BaseModel):
    """A ticket's reopen read: ``reopened_at`` None means read and not reopened. A ticket not listed was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str = Field(min_length=1)
    reopened_at: AwareDatetime | None = None


class ModelReopenSource(_ModelSource):
    tickets: tuple[ModelReopenFact, ...] = ()


class ModelRsdArmOutcomesRequest(BaseModel):
    """The contract's config block, every source with its read time and basis, and ``now``. The rows source is required; the others may be unread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    config: ModelRsdArmOutcomesConfig
    rows: ModelRowsSource
    pull_requests: ModelPrSource | None = None
    receipts: ModelReceiptSource | None = None
    reopens: ModelReopenSource | None = None


class ModelBlockedOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    lane: str
    missing_item: str
    cause_label: str = ""
    source_cell: str = ""
    cause_state: EnumClosingCauseState = EnumClosingCauseState.CANNOT_TELL


class ModelArmReport(BaseModel):
    """One group's outcomes. A figure None is unread (its source was not read or does not cover the group), never zero."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    arm: EnumRsdArm
    n_tickets: int
    n_mature: int
    claims_mature: int
    open_lanes_mature: int
    lane_hours_mature: float
    handoff_first_accepted: int
    handoff_first_refused: int
    no_handoff: int
    merged: int | None
    not_merged: int | None
    reds_after_handoff: int | None
    median_claim_to_merge_hours: float | None
    lane_hours: float
    open_lanes: int
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: float | None
    reopened_within_window: int | None
    reclaimed_within_window: int
    blocked_count: int
    blocked: tuple[ModelBlockedOutcome, ...]
    clean: int
    clean_pending_window: int
    clean_unknown: int
    clean_fraction: float | None
    clean_per_lane_hour: float | None
    line: str


class ModelComparison(BaseModel):
    """The pre-registered primary outcome of rsd against control, with its counts. No verdict below the minimum n per arm."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumComparisonState
    primary_outcome: str
    min_tickets_per_arm: int
    rsd_n: int
    control_n: int
    rsd_clean: int
    control_clean: int
    rsd_lane_hours: float
    control_lane_hours: float
    difference_per_lane_hour: float | None
    line: str


class EnumRsdVersionVerdict(StrEnum):
    NONE = "none"
    KEEP_2 = "keep-2"
    DROP_2 = "drop-2"


class ModelRsdVersionReport(BaseModel):
    """One RSD version's jobs (the rsd= cell). A figure None is unread or has nothing to divide by, never zero."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    n_tickets: int
    n_jobs: int
    open_jobs: int
    ready_prs: int
    came_back: int
    #: came_back over the ready pull requests that came back or whose return window has closed
    share: float | None
    pending_window: int
    #: ready pull requests whose red-after-hand-off fact no source read
    reds_unread: int
    merged_prs: int | None
    job_minutes: float
    minutes_per_merged_pr: float | None
    #: jobs that ended rsd-check=NO-CHANGE plus lines the check before sending ended with no job
    found_done: int
    #: CLAIM to TERMINAL minutes of the NO-CHANGE jobs; an ended line sent no job and adds none
    found_done_job_minutes: float
    #: the rsd-handover= cells of the version's TERMINALs, one per job
    handover_ready: int
    handover_not_ready: int
    handover_cannot_check: int
    line: str


class EnumClosingRefusal(StrEnum):
    """Why a closing row closed no start. A refused row gives no minutes, closure, pull request, check or block."""

    BLANK_NAME = "blank-name"
    TWO_NAMES = "two-names"
    UNKNOWN_CLAIM = "unknown-claim"
    NOT_OBSERVED = "not-observed"  # the named start is before the history read
    FUTURE_CLAIM = "future-claim"
    WRONG_TICKET = "wrong-ticket"
    RUN_MISMATCH = "run-mismatch"
    AMBIGUOUS_CLAIM = "ambiguous-claim"
    ALREADY_CLOSED = "already-closed"
    NO_TICKET = "no-ticket"
    NO_OPEN_CLAIM = "no-open-claim"


class ModelClaimStart(BaseModel):
    """One CLAIM of a lane, as the binding of a closing row sees it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row: int  # its place in the rows read; a later row of the same instant has the higher one
    at: AwareDatetime
    tickets: frozenset[str]
    run: str = ""
    closed: bool = False


class ModelClosingFacts(BaseModel):
    """One TERMINAL, as the binding sees it. ``names`` are its closes-CLAIM=, closes-claim= and closes= values in row order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: AwareDatetime
    lane: str
    tickets: frozenset[str]
    run: str = ""
    names: tuple[str, ...] = ()


class ModelClosingRefusalCount(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumClosingRefusal
    count: int = Field(ge=1)


class ModelUnmatchedClosingRow(BaseModel):
    """A closing row that closed nothing, referred to by its instant and place in the rows read, with no text of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumClosingRefusal
    ref: str


class ModelRsdArmOutcomesResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    baseline_covered_days: float
    assignment_violations: tuple[str, ...]
    standing_excluded: int
    rollout_excluded: int
    history_excluded: int
    none_only: int
    unassigned: int
    before_install: int
    rsd_undelivered: int
    control_contaminated: int
    arms: tuple[ModelArmReport, ...]
    comparison: ModelComparison
    version2_excluded: int
    versions: tuple[ModelRsdVersionReport, ...]
    version_verdict: EnumRsdVersionVerdict
    #: closing rows that closed the start they name, and that took the newest open start of their lane and ticket
    closed_by_name: int
    closed_unnamed: int
    closing_refusals: tuple[ModelClosingRefusalCount, ...]
    unmatched_closing_rows: tuple[ModelUnmatchedClosingRow, ...]
    lines: tuple[str, ...]
