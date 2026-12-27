# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed inputs and outputs of the sprint closer."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.closer_guard_facts import ModelCloserVerdictCounts
from omnimarket.models.closer_run_verdict import (
    ModelCloserRunVerdictRequest,
    ModelCloserRunVerdictResult,
)
from omnimarket.models.criterion_reading import ModelCriterionReading
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    UNBOUND_LABEL,
    ModelRecordedRunAnswer,
)


class EnumCheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NOT_RUN = "not_run"


class EnumCheckRetryCause(StrEnum):
    """An unrun check's cause that passes by itself, so a later read of the ticket can run the check."""

    PRODUCT_CLONE_BEHIND = "product_clone_behind"
    TICKET_READ_UNANSWERED = "ticket_read_unanswered"


class EnumCloserVerdict(StrEnum):
    CLOSE = "close"
    LEAVE = "leave"


class EnumCloserAction(StrEnum):
    SET_DONE = "set_done"
    COMMENT_MISSING = "comment_missing"
    COMMENT_EVIDENCE = "comment_evidence"
    NO_CHANGE = "no_change"


class EnumFalsifierKind(StrEnum):
    """What evidence a criterion's falsifier asks for, as far as the closer can tell."""

    TEST_RUN = "test_run"
    UNDETERMINED = "undetermined"
    # An "integrated:" requirement: answered only by a second worker's lab reading of its current text.
    LAB_READING = "lab_reading"


class EnumLabReadingHold(StrEnum):
    """Why an "integrated:" requirement stays open. Unread is never reported as absent."""

    NO_SOURCE = "no_source"
    READINGS_UNREAD = "readings_unread"
    NO_READING = "no_reading"
    OLDER_TEXT = "older_text"
    NOT_MET = "not_met"
    READER_COULD_NOT_READ = "reader_could_not_read"
    CHANGES_UNREAD = "changes_unread"
    NO_MERGED_CHANGE = "no_merged_change"
    NO_REVISION = "no_revision"
    REVISION_LACKS_CHANGE = "revision_lacks_change"
    CONTAINMENT_UNREAD = "containment_unread"
    MERGE_TIME_UNREAD = "merge_time_unread"
    READER_STARTED_BEFORE_MERGE = "reader_started_before_merge"
    # A second reading of a requirement the closer cannot read as a test run (OMN-28336).
    CHECK_NOT_NAMED = "check_not_named"
    CONTRACT_TIME_UNREAD = "contract_time_unread"
    READER_STARTED_BEFORE_CONTRACT_CHANGE = "reader_started_before_contract_change"
    # Who read it, from the work record (OMN-28563).
    AUTHORSHIP_UNREAD = "authorship_unread"
    WORK_RECORD_UNREAD = "work_record_unread"
    READER_UNKNOWN = "reader_unknown"
    AUTHOR_UNKNOWN = "author_unknown"
    READER_IS_AUTHOR = "reader_is_author"
    READER_SHARES_AUTHOR_SESSION = "reader_shares_author_session"
    # Whether the check can fail.
    NO_CONTROL = "no_control"
    CONTROL_PASSES = "control_passes"
    REVISION_NOT_MERGED = "revision_not_merged"
    AMBIGUOUS_JOIN = "ambiguous_join"
    # Readings stored at one time with opposite verdicts: held, neither is chosen.
    READINGS_TIED = "readings_tied"
    # The four fields a second reading is joined to a check result by, on each side.
    READING_NAMES_NO_RUN = "reading_names_no_run"
    READING_NAMES_NO_DIGEST = "reading_names_no_digest"
    CHECK_RUN_UNKNOWN = "check_run_unknown"
    CHECK_REVISION_UNKNOWN = "check_revision_unknown"
    CHECK_DIGEST_UNKNOWN = "check_digest_unknown"
    OTHER_CHECK_RUN = "other_check_run"
    # A check the closer ran itself has a new run id on every pass, so no reading of it can be joined.
    NEEDS_RECORDED_RUN = "needs_recorded_run"
    # The whole name of the repository the run fetched, against the clone's origin.
    REPOSITORY_ORIGIN_UNKNOWN = "repository_origin_unknown"
    OTHER_REPOSITORY_ORIGIN = "other_repository_origin"
    READER_PROPOSED_BINDING = "reader_proposed_binding"


class EnumReadingKind(StrEnum):
    """What a second worker has to do to answer an owed requirement."""

    JUDGE_BOUND_TEST = "judge_bound_test"
    READ_RUNNING_SYSTEM = "read_running_system"


class ModelWorkClaim(BaseModel):
    """One CLAIM row of the work record: who took a ticket, in which run, for which session, and when."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    lane: str
    run: str = ""
    parent: str = ""
    # The worker session the lane ran in, where the row names one.
    session: str = ""
    opened_at: datetime


class EnumAuthorshipSource(StrEnum):
    """A record that names who authored a ticket's change, besides the CLAIM rows."""

    CONTRACT_PROPOSERS = "contract_proposers"
    CHANGE_COMMITTERS = "change_committers"
    VERDICT_COMMENTERS = "verdict_commenters"
    # The reader's own closing row for the ticket; its names are the runs whose closing row shows a pushed commit.
    READER_CLOSING_ROW = "reader_closing_row"


class ModelAuthorshipRead(BaseModel):
    """One source read for who authored: how much of it was read, when, to which revision, and whom it names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: EnumAuthorshipSource
    complete: bool
    read_at: datetime
    ticket_id: str = Field(default="", description="The ticket it was read for.")
    revision: str = Field(
        default="",
        description="The merged changes it was read for, as change_revision words them.",
    )
    # Lanes, runs or sessions the source names as an author.
    names: tuple[str, ...] = ()


class ModelAuthorshipRecord(BaseModel):
    """Every authorship read of one ticket; a source left out was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reads: tuple[ModelAuthorshipRead, ...] = ()
    reading_only_runs: tuple[str, ...] = Field(
        default=(), description="Runs whose closing row shows a reading and no change."
    )


class ModelLabReadingHold(BaseModel):
    """One open "integrated:" requirement and its typed reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    reason: EnumLabReadingHold
    detail: str


class ModelMergedChange(BaseModel):
    """One merged change of the ticket; a part that could not be read is None."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    name: str = Field(description="<repo>#<n>, or <repo>@<sha> for a commit.")
    commit: str | None = None
    merged_at: datetime | None = Field(
        default=None, description="The merge commit's committer time."
    )


class ModelAuthorshipAsk(BaseModel):
    """What the reads of who authored are made for: one ticket, its merged changes and its readers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    reader_runs: tuple[str, ...] = ()
    changes: tuple[ModelMergedChange, ...] = ()
    revision: str = ""
    contract_ref: str | None = None
    check_ids: tuple[str, ...] = ()
    not_before: datetime = Field(
        description="A read made earlier than this does not count."
    )


class ModelChangeContainment(BaseModel):
    """Whether one read revision contains one merge commit; None when that cannot be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    commit: str
    revision: str
    contained: bool | None


class ModelMergedState(BaseModel):
    """Whether one revision is merged: on the base branch, or with the tree of a merged change; None when unread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    revision: str
    merged: bool | None
    # The commit on the base branch that holds the revision's files: itself, or the merged change with its tree.
    commit: str | None = None


class ModelRecordedRunNeeded(BaseModel):
    """A check the closer ran itself, which a lab host has to run and record before a reading can count."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str
    command: str
    repository: str
    revision: str


class ModelReadingOwed(BaseModel):
    """One requirement that only a second worker's reading stands between and its ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    label: str
    criterion_hash: str
    repositories: tuple[str, ...]
    kind: EnumReadingKind = EnumReadingKind.READ_RUNNING_SYSTEM
    checks: tuple[str, ...] = Field(
        default=(),
        description="The passing checks a reading that judges the bound test may name.",
    )
    recorded_runs_needed: tuple[ModelRecordedRunNeeded, ...] = Field(
        default=(),
        description="The named checks that have no recorded lab run, with what to run and at which revision.",
    )


def _owed_order(owed: ModelReadingOwed) -> tuple[int, str, int, str]:
    number = owed.ticket_id.rpartition("-")[2]
    label = owed.label.removeprefix("AC")
    return (
        int(number) if number.isdigit() else 0,
        owed.ticket_id,
        int(label) if label.isdigit() else 0,
        owed.label,
    )


class ModelTestTarget(BaseModel):
    """One test file or directory a test command runs, with its selection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    node: str = ""
    keyword: str = Field(default="", description="The -k expression, empty for none.")
    marker: str = Field(default="", description="The -m expression, empty for none.")


class ModelCriterionFalsifier(BaseModel):
    """One labelled criterion's falsifier, typed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    kind: EnumFalsifierKind = EnumFalsifierKind.UNDETERMINED
    targets: tuple[ModelTestTarget, ...] = ()
    repository: str = Field(
        default="", description="The repository the falsifier says it runs in."
    )
    reason: str = Field(
        default="", description="Why the kind is undetermined; empty for a test run."
    )


class ModelCheckResult(BaseModel):
    """One dod_verify check as the verifier reported it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence_id: str
    status: EnumCheckStatus
    binds: tuple[str, ...] = ()
    detail: str = ""
    retry_cause: EnumCheckRetryCause | None = None
    proof_class: str = Field(
        default="", description="What dod_verify says a pass of this check bound."
    )
    test_commands: tuple[str, ...] = Field(
        default=(), description="The commands the passing check ran."
    )
    repositories: tuple[str, ...] = Field(
        default=(), description="Repository names the check ran in."
    )
    contract_revision: tuple[str, str] | None = Field(
        default=None,
        description="Repository and full commit the lab commands were read at; None when dod_verify named none.",
    )
    lab_commands: tuple[str, ...] = Field(
        default=(),
        description="The check's lab commands as the contract states them; dod_verify started none of them.",
    )
    record_labels: tuple[str, ...] = Field(
        default=(),
        description="The labels the contract's lab check names, drafts included: the labels its recorded runs carry.",
    )

    run: str = Field(
        default="",
        description="The run that gave this result: the lab unit, else the verifier's run; empty when unknown.",
    )
    revisions: tuple[tuple[str, str], ...] = Field(
        default=(),
        description="Repository and full commit of each tree the check ran against; empty when unknown.",
    )
    words_digest: str = Field(
        default="",
        description="The digest of the check's command words; empty when it names none.",
    )
    repository_identities: tuple[str, ...] = Field(
        default=(),
        description="The whole owner/name of each repository a recorded run fetched; empty without that proof.",
    )

    @property
    def lab_labels(self) -> tuple[str, ...]:
        """The labels a recorded run of this check is looked up under.

        ``binds`` leaves a draft binding out, so it proves no criterion; the recorder still labels its run with it.
        """
        return self.record_labels or self.binds or (UNBOUND_LABEL,)


class ModelAuthorshipReadSettings(BaseModel):
    """How old a read of who authored a change may be, from the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    authorship_read_max_age_s: int = Field(
        gt=0, description="Greatest age of a read at the decision, in seconds."
    )


class ModelTicketEvidence(BaseModel):
    """Everything the eligibility rule reads about one ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    title: str = ""
    state: str = ""
    assignee: str | None = None
    is_collaborator: bool = False
    criteria: tuple[str, ...] = Field(
        default=(), description="AC labels parsed from the ticket."
    )
    criteria_ticked: tuple[str, ...] = Field(
        default=(), description="AC labels whose checkbox is ticked."
    )
    falsifiers: tuple[ModelCriterionFalsifier, ...] = Field(
        default=(), description="The typed falsifier of each labelled criterion."
    )
    requirement_holds: tuple[str, ...] = Field(
        default=(),
        description="Each requirement number the closer cannot judge, with the reason.",
    )
    decided_at: datetime | None = Field(
        default=None, description="The decision time, read from the clock once."
    )
    authorship_read_max_age_s: int | None = None
    authorship_read_limit_error: str | None = None
    authorship: ModelAuthorshipRecord | None = Field(
        default=None,
        description="Who authored besides the claimants; None when that was not read.",
    )
    repository_origins: tuple[tuple[str, str], ...] = Field(
        default=(),
        description="Each repository name and the owner/name of its clone's origin.",
    )
    contract_ref: str | None = Field(
        default=None, description="repo@sha:path of the contract dod_verify ran."
    )
    contract_error: str | None = Field(
        default=None, description="Why dod_verify found or ran no contract."
    )
    checks: tuple[ModelCheckResult, ...] = ()
    seen_running: tuple[str, ...] = Field(
        default=(), description="Integration readings naming the change SEEN RUNNING."
    )
    seen_running_error: str | None = Field(
        default=None,
        description="Why the integration readings could not be read; None when they were.",
    )
    merged_prs: tuple[str, ...] | None = Field(
        default=None,
        description="<repo>#<n> of each merged PR naming the ticket; None when the PR state was not read.",
    )
    open_prs: tuple[str, ...] = Field(
        default=(), description="<repo>#<n> of each open PR naming the ticket."
    )
    child_count: int | None = Field(
        default=None, description="Child tickets of the ticket; None when not read."
    )
    criterion_hashes: dict[str, str] = Field(
        default_factory=dict,
        description="The hash of each labelled requirement's text as this read of the ticket shows it.",
    )
    readings: tuple[ModelCriterionReading, ...] | None = Field(
        default=None,
        description="The ticket's lab readings; None when no source is declared or it could not be read.",
    )
    readings_error: str | None = Field(
        default=None,
        description="Why the declared source of readings could not be read.",
    )
    readings_tied: tuple[str, ...] = Field(
        default=(),
        description="Labels whose newest readings were stored at one time with opposite verdicts.",
    )
    merged_changes: tuple[ModelMergedChange, ...] | None = Field(
        default=None,
        description="The ticket's merged changes; None when they could not be listed.",
    )
    containments: tuple[ModelChangeContainment, ...] = ()
    merged_states: tuple[ModelMergedState, ...] = Field(
        default=(),
        description="Whether each revision a reading names is merged; a revision left out is unread.",
    )
    work_claims: tuple[ModelWorkClaim, ...] | None = Field(
        default=None,
        description="The CLAIM rows of the ticket and of each reader's run; None when they were not read.",
    )
    work_claims_error: str | None = Field(
        default=None, description="Why the work record could not be read."
    )
    contract_changed_at: datetime | None = Field(
        default=None,
        description="Committer time of the last change of the contract file; None when it could not be read.",
    )
    recorded_runs: tuple[ModelRecordedRunAnswer, ...] = Field(
        default=(),
        description="One answer per lab check and label, from the recorded runs.",
    )


class EnumCloserRefusal(StrEnum):
    """A refusal the closer names by type, beside the text in ``missing``."""

    MERGED_NOT_PROVEN_RUNNING = "merged_not_proven_running"


class ModelEligibility(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    verdict: EnumCloserVerdict
    basis: str = Field(default="", description="checks | empty when left.")
    refusal: EnumCloserRefusal | None = None
    evidence: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    lab_answered: tuple[str, ...] = Field(
        default=(), description="Requirements a lab reading answers."
    )
    lab_holds: tuple[ModelLabReadingHold, ...] = ()


class ModelSprintCloserExclusions(BaseModel):
    """The ``sprint_closer_exclusions`` overlay: the tickets the closer never sets Done.

    The key is required: a deployment that excludes nothing says so with an empty list.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    excluded_ticket_ids: tuple[str, ...]


class ModelSprintCloserLimits(BaseModel):
    """The ``node_sprint_closer_effect`` record of the settings store: the closer's time limits of a ticket read.

    Every key is required and none has a default: a value that is not stored refuses the run.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    activity_heartbeat_timeout_seconds: int = Field(
        ge=1,
        description="Silence after which a ticket read is taken as cut by an ended worker.",
    )
    activity_heartbeat_interval_seconds: float = Field(
        gt=0, description="How often a running ticket read says it is alive."
    )

    @model_validator(mode="after")
    def _beats_before_the_timeout(self) -> ModelSprintCloserLimits:
        if (
            self.activity_heartbeat_interval_seconds
            >= self.activity_heartbeat_timeout_seconds
        ):
            raise ValueError(
                "activity_heartbeat_interval_seconds must be under activity_heartbeat_timeout_seconds"
            )
        return self


class ModelCloseoutRuling(BaseModel):
    """What the closeout decision node answered about one ticket the eligibility rule would close."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    may_close: bool
    missing: tuple[str, ...] = ()
    verdict: ModelCloserVerdictCounts | None = Field(
        default=None, description="The verifier counters the answer rests on."
    )


class ModelTicketDecision(BaseModel):
    """The eligibility verdict plus what the closer does about it, and the comment it writes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    eligibility: ModelEligibility
    action: EnumCloserAction
    fingerprint: str
    comment: str | None = None


class ModelTicketOutcome(BaseModel):
    """One ticket activity's result: the decision and what was written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    assignee: str | None = None
    verdict: EnumCloserVerdict
    action: EnumCloserAction
    missing: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    commented: bool = False
    state_set: str | None = None
    dry_run: bool = True
    error: str | None = Field(
        default=None,
        description="Why the ticket activity failed after its last attempt; the ticket keeps its state.",
    )
    integration_rows_error: str | None = Field(
        default=None,
        description="Error class of a refused or failed integration-rows read; the verdict rests on the other bases.",
    )
    readings_owed: tuple[ModelReadingOwed, ...] = ()
    unread_reason: str | None = Field(
        default=None,
        description="Why the ticket was not read; it is not judged, nothing is written, and the next run takes it first.",
    )


class ModelSprintCloserPlan(BaseModel):
    """The declared settings one workflow run uses (from contract.yaml plus the trigger)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project_id: str
    owner_assignees: tuple[str, ...]
    actor: str
    dry_run: bool = True
    trigger: str = "manual"
    ticket_ids: tuple[str, ...] = Field(
        default=(), description="Restrict the run to these tickets when set."
    )
    activity_timeout_seconds: int = 1200
    activity_max_attempts: int = 3
    retry_initial_seconds: int = 10


class ModelSprintCloserTicketList(BaseModel):
    """The list activity's answer: the tickets in reading order and the worker's limits for reading them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_ids: tuple[str, ...]
    batch_width: int = Field(ge=1, description="Tickets read at once.")
    run_budget_seconds: int = Field(
        ge=1, description="No ticket starts after this long."
    )
    heartbeat_timeout_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Silence after which a ticket read counts as cut; None in a list recorded before heartbeats.",
    )
    heartbeat_interval_seconds: float | None = Field(
        default=None,
        gt=0,
        description="How often each ticket read of this run beats; read together with the silence above.",
    )


class ModelSprintCloserRunResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow_id: str
    trigger: str
    seen_running_marks: tuple[str, ...] = ()
    outcomes: tuple[ModelTicketOutcome, ...] = ()
    not_reached: tuple[str, ...] = Field(
        default=(),
        description="Tickets not started before the run budget ran out; the next run reads them after the unread ones.",
    )
    readings_owed: tuple[ModelReadingOwed, ...] = Field(
        default=(),
        description="Every requirement of a ticket that nothing but lab readings stops, sorted.",
    )
    run_verdict: ModelCloserRunVerdictResult | None = Field(
        default=None,
        description="node_closer_run_verdict_compute's answer on the run; None when the run did not ask.",
    )


def run_verdict_request_of(
    listed: Iterable[str],
    outcomes: Iterable[ModelTicketOutcome],
    not_reached: Iterable[str],
) -> ModelCloserRunVerdictRequest:
    """One run's facts for the verdict node: a ticket that could not be read or decided is in ``errors``,
    whether its activity used all its attempts (``error``) or ended on an unanswered read (``unread_reason``)."""
    errors: dict[str, str] = {}
    for outcome in outcomes:
        text = outcome.error if outcome.error is not None else outcome.unread_reason
        if text is not None:
            errors[outcome.ticket_id] = text
    return ModelCloserRunVerdictRequest(
        listed=list(listed), errors=errors, not_reached=list(not_reached)
    )


def readings_owed_of(
    outcomes: Iterable[ModelTicketOutcome],
) -> tuple[ModelReadingOwed, ...]:
    """The readings owed by one run's tickets, in an order that does not depend on the order they were read."""
    return tuple(
        sorted(
            (owed for outcome in outcomes for owed in outcome.readings_owed),
            key=_owed_order,
        )
    )
