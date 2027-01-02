# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed inputs and outputs of the sprint closer."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    model_validator,
)
from pydantic_core import PydanticCustomError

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
from omnimarket.models.model_guarded_done import ModelExpectedTicket
from omnimarket.models.model_linear_snapshot import ModelLinearSnapshot
from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits
from omnimarket.models.readings_owed import ModelReadingOwed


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
    settings: str = Field(
        default="",
        description="The raw text in front of the test command: the settings it asks for.",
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

    @property
    def lab_labels(self) -> tuple[str, ...]:
        """The labels a recorded run of this check is looked up under.

        ``binds`` leaves a draft binding out, so it proves no criterion; the recorder still labels its run with it.
        """
        return self.record_labels or self.binds or (UNBOUND_LABEL,)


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
    criterion_texts: dict[str, str] = Field(
        default_factory=dict, description="Each labelled criterion's own words."
    )
    falsifiers: tuple[ModelCriterionFalsifier, ...] = Field(
        default=(), description="The typed falsifier of each labelled criterion."
    )
    requirement_holds: tuple[str, ...] = Field(
        default=(),
        description="Each requirement number the closer cannot judge, with the reason.",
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
    merged_changes: tuple[ModelMergedChange, ...] | None = Field(
        default=None,
        description="The ticket's merged changes; None when they could not be listed.",
    )
    containments: tuple[ModelChangeContainment, ...] = ()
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


class EnumLeftOutReason(StrEnum):
    """Why a ticket of the hourly list is not read by a run; the first that applies is counted."""

    NO_MERGED_CHANGE = "no_merged_change"
    NO_LABELLED_REQUIREMENT = "no_labelled_requirement"
    REQUIREMENT_NOT_JUDGEABLE = "requirement_not_judgeable"
    OPEN_CHILDREN = "open_children"


class ModelTicketChoice(BaseModel):
    """The tickets a run takes from the list, and the rest counted by reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_ids: tuple[str, ...] = ()
    listed: int = Field(default=0, ge=0, description="Tickets on the list.")
    left_out: dict[EnumLeftOutReason, int] = Field(default_factory=dict)


class ModelTicketSelection(ModelTicketChoice):
    """A choice with the time of the list it was made from, or why the list was not used."""

    list_read_at: str | None = None
    list_unread: str | None = None


class ModelSprintCloserTicketListSettings(BaseModel):
    """The ``sprint_closer_ticket_list`` record of the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_list_max_age_s: int = Field(
        ge=1, description="Seconds since the tickets of the list were last read well."
    )


class ModelTicketListReadRequest(BaseModel):
    """Which folder holds the hourly ticket list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    folder: str = Field(min_length=1)


class ModelTicketListRead(BaseModel):
    """The list and the instant it is judged by, or why it was not used: exactly one of the two."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot: ModelLinearSnapshot | None = None
    written_at: str | None = None
    unread: str | None = None

    @model_validator(mode="after")
    def _one_of_list_or_reason(self) -> ModelTicketListRead:
        if (self.snapshot is None) == (self.unread is None):
            raise ValueError("a read holds a list or the reason there is none")
        if (self.snapshot is None) != (self.written_at is None):
            raise ValueError("a list and its write time come together")
        return self


class ModelTicketChoiceRequest(BaseModel):
    """The list and the number each ticket is sorted by (the lower is read first)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot: ModelLinearSnapshot
    read_numbers: dict[str, int] = Field(default_factory=dict)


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


class EnumLiveWriteRefusal(StrEnum):
    """Why a live run may not write for a ticket."""

    NO_APPROVAL = "no_approval"
    APPROVAL_EMPTY = "approval_empty"
    ANOTHER_TICKET = "approval_names_another_ticket"
    NUMBER_ONLY_IN_TEXT = "approval_only_contains_the_number"
    APPROVAL_UNREAD = "approval_unread"
    NO_CLAIM = "no_claim"
    CLAIM_NOT_HELD = "claim_not_held"
    CLAIM_EXPIRED = "claim_expired"
    REQUEST_ALREADY_SENT = "request_already_sent"


class EnumApprovalEntryState(StrEnum):
    APPROVED = "approved"
    CLAIMED = "claimed"
    # Written before the one request leaves; with no answer it stays, and nothing sends or frees it.
    SENDING = "sending"
    USED = "used"


class EnumClaimRequest(StrEnum):
    """What became of a claim's one request (OMN-28562)."""

    # The claim ended and it is certain that nothing was sent.
    NOT_SENT = "not_sent"
    # Committed to send: the request went out or may have, and no answer is stored.
    MAYBE_SENT = "maybe_sent"
    ANSWERED = "answered"


class ModelCloseFrozen(BaseModel):
    """What a claim's one request was decided on, stored with the entry at the send's commit (OMN-28562)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(min_length=1)
    ticket_state: str
    assignee: str
    # A previously spent claim can predate the guarded write. Never amend its audit record.
    expected: ModelExpectedTicket | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    verdict_digest: str
    verdict_home: str
    evidence_head: str
    limits_revision: int = Field(ge=1)
    # The grant is named by the record revision it was claimed on and the claim's write id; it has no id of its own.
    grant_revision: int = Field(ge=1)
    claim_write_id: str = Field(min_length=1)


class ModelSprintCloserApprovalEntry(BaseModel):
    """One ticket's grant: until when it holds and, once claimed, the one run that may send its one request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumApprovalEntryState
    valid_until: AwareDatetime
    grant_revision: int | None = Field(default=None, ge=1)
    run_id: str | None = None
    claim_write_id: str | None = None
    claimed_at: AwareDatetime | None = None
    # The revision of the stored limits the claim was taken under, and what its request was decided on.
    limits_revision: int | None = Field(default=None, ge=1)
    frozen: ModelCloseFrozen | None = None
    # None on a claim that has not ended or sent, and on an entry stored before the field existed.
    request: EnumClaimRequest | None = None

    @model_validator(mode="after")
    def _a_claim_is_whole(self) -> ModelSprintCloserApprovalEntry:
        claim = (
            self.grant_revision,
            self.run_id,
            self.claim_write_id,
            self.claimed_at,
        )
        if self.state is EnumApprovalEntryState.APPROVED:
            facts = (*claim, self.limits_revision, self.frozen, self.request)
            if any(part is not None for part in facts):
                raise ValueError("an approved entry holds no claim")
        elif not all(claim):
            raise ValueError("a claimed, sending or used entry names its whole claim")
        return self

    @property
    def claim_unsent(self) -> bool:
        """Claimed and certain that no request left: the one entry a run may send for, or end, or free."""
        return self.state is EnumApprovalEntryState.CLAIMED and self.request in (
            None,
            EnumClaimRequest.NOT_SENT,
        )


class ModelCloseClaim(BaseModel):
    """The claim one run holds: the one ticket it may send one request for, as the store holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    write_id: str = Field(min_length=1)
    grant_revision: int = Field(ge=1)
    claimed_at: AwareDatetime
    valid_until: AwareDatetime
    limits_revision: int = Field(ge=1)


class ModelCloseReport(BaseModel):
    """What one claimed run did about its ticket, each fact apart."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requested: bool = False
    acknowledged: bool = False
    changed_by_run: bool = False
    observed_done: bool | None = None
    unknown_outcome: bool = False
    # A request went out and its end is not in the store.
    not_recorded: bool = False
    detail: str = ""


class ModelCloseReady(BaseModel):
    """A claimed run's answer that its ticket may close. It permits nothing: only the dispatch's own commit does."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(min_length=1)
    ticket_state: str
    # Empty when the ticket is unassigned.
    assignee: str
    verdict: ModelCloserVerdictCounts | None = None
    verdict_home: str = Field(min_length=1)
    expected: ModelExpectedTicket | None = None
    evidence_head: str = ""


def _raw(entry: object) -> str:
    """An entry as stored: 1 and 1.0, or two spellings of one time, are not the same."""
    return json.dumps(entry, sort_keys=True)


def _entry_state(entry: object) -> object:
    return entry.get("state") if isinstance(entry, Mapping) else None


def _kept_as_stored(entry: object) -> str | None:
    """Why a stored entry may not be replaced or removed; None when it may be.

    A claim in use, or a used one whose request may have been sent: only a used entry that says its request was not
    sent, or was answered, has ended.
    """
    state = _entry_state(entry)
    if state in ("claimed", "sending"):
        return "is in use and stands as stored"
    if (
        state == "used"
        and isinstance(entry, Mapping)
        and entry.get("request") not in ("not_sent", "answered")
    ):
        return "may have sent its request and stands as stored"
    return None


class ModelSprintCloserLiveApproval(BaseModel):
    """The ``sprint_closer_live_approval`` record: the tickets a live run may write for, each named in full."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    approved_ticket_ids: tuple[str, ...]
    entries: dict[str, ModelSprintCloserApprovalEntry] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _a_write_keeps_claims_in_use(cls, data: object, info: ValidationInfo) -> object:
        """A settings write (OMN-28562): the context holds the stored document, and the raw entries are compared.

        A claimed or sending entry, and a used one whose request may have been sent (maybe_sent, or no request value),
        stands as stored, byte for byte. A new or changed entry is in state approved and replaces nothing, an approved
        one or an ended used one. With no stored document in the context nothing is judged.
        """
        if not info.context or "live_document" not in info.context:
            return data
        if not isinstance(data, Mapping):
            return data
        proposed = data.get("entries", {})
        if not isinstance(proposed, Mapping):
            return data  # the field's own validation refuses it
        live = info.context["live_document"]
        held = live.get("entries") if isinstance(live, Mapping) else None
        if not isinstance(held, Mapping):
            held = {}
        for ticket in sorted({*held, *proposed}):
            before, after = held.get(ticket), proposed.get(ticket)
            if ticket in held and ticket in proposed and _raw(before) == _raw(after):
                continue
            kept = _kept_as_stored(before) if ticket in held else None
            if kept is not None:
                state = _entry_state(before)
                why = kept
            elif ticket not in proposed:
                continue
            elif _entry_state(after) != "approved":
                state = _entry_state(after)
                why = "is written in state approved only"
            elif ticket in held and _entry_state(before) not in ("approved", "used"):
                state = _entry_state(before)
                why = "is replaced only when approved or used"
            else:
                continue
            raise PydanticCustomError(
                "overlay_write_rule",
                "entry {ticket} in state {state} {why}",
                {"ticket": ticket, "state": str(state), "why": why},
            )
        return data


class ModelLiveApprovalReading(BaseModel):
    """One read of the approval: its tickets, no record (both None), or why it was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    approved_ticket_ids: tuple[str, ...] | None = None
    unread_reason: str | None = None
    # The store's revision of the record that answered, and which store was asked.
    revision: int | None = None
    source: str | None = None
    entries: dict[str, ModelSprintCloserApprovalEntry] = Field(default_factory=dict)


class ModelStrictApprovalReadRequest(BaseModel):
    """One strict read of the approval: the highest revision seen before in the run, which the answer may not go below."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    floor_revision: int | None = Field(default=None, ge=1)
    # The lane the command read; None leaves the lane to the loader's overlay, an empty one is unread.
    bus_lane: str | None = None


class ModelLiveWriteRequest(BaseModel):
    """One write the closer is about to make; a dry run reads no approval."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dry_run: bool
    ticket_id: str
    approval: ModelLiveApprovalReading | None = None
    claim_required: bool = False


class ModelLiveWriteDecision(BaseModel):
    """Write, or refuse with a reason; a dry run does neither and names no refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    write: bool
    refusal: EnumLiveWriteRefusal | None = None
    detail: str = ""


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
    write_refusal: EnumLiveWriteRefusal | None = Field(
        default=None,
        description="Why a live run made no further write for this ticket; None when nothing was refused.",
    )
    write_refusal_detail: str | None = None
    close_ready: ModelCloseReady | None = None
    close_report: ModelCloseReport | None = Field(
        default=None, description="Set for a claimed run only."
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


# Validation context key: set only to replay a run recorded before the owner list could be refused.
ACCEPT_RECORDED_OWNERS = "accept_recorded_owners"


def _is_id_shaped(entry: str) -> bool:
    try:
        UUID(entry)
    except ValueError:
        return False
    return True


class ModelSprintCloserPlan(BaseModel):
    """The declared settings one workflow run uses (from contract.yaml plus the trigger)."""

    # The refusal below is logged, and the input holds assignee names.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    @model_validator(mode="before")
    @classmethod
    def _without_the_retired_project(cls, data: object) -> object:
        """A schedule or a run recorded before OMN-28333 carries ``project_id``; it is dropped and never read."""
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k != "project_id"}
        return data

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
    claim: ModelCloseClaim | None = Field(
        default=None,
        description="The one claim a live run sends its one request under.",
    )
    limits: ModelSprintCloserRunLimits | None = Field(
        default=None,
        description="The stored limits this run read; None before the list activity has read them.",
    )

    @property
    def unstartable_reason(self) -> str | None:
        """Why no approval may be spent on a run of this plan; None when one may."""
        if not any(o.strip() for o in self.owner_assignees):
            return (
                "owner_assignees is empty; every ticket would read as a collaborator's"
            )
        return None

    @model_validator(mode="after")
    def _owner_list_can_match(self, info: ValidationInfo) -> ModelSprintCloserPlan:
        """Owners are compared with the name the ticket read answers, so a list that can match nobody is refused."""
        if info.context and info.context.get(ACCEPT_RECORDED_OWNERS):
            return self
        ids = sum(_is_id_shaped(entry.strip()) for entry in self.owner_assignees)
        if ids:
            raise ValueError(
                f"owner_assignees holds {ids} id-shaped entries; it is compared with assignee names, so an id "
                "matches nobody"
            )
        if not self.dry_run and not any(o.strip() for o in self.owner_assignees):
            raise ValueError(
                "owner_assignees is empty in a live run; every ticket would read as a collaborator's"
            )
        return self


class ModelSprintCloserTicketList(ModelTicketSelection):
    """The list activity's answer: the tickets in reading order and the worker's limits for reading them."""

    batch_width: int = Field(ge=1, description="Tickets read at once.")
    publish_max_attempts: int | None = Field(
        default=None,
        ge=1,
        description="Attempts of the owed readings publication; None in a list recorded before the run published.",
    )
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
    limits: ModelSprintCloserRunLimits | None = Field(
        default=None, description="The stored limits the run's tickets are read under."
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
    listed: int = Field(default=0, description="Tickets on the list the run read.")
    left_out: dict[EnumLeftOutReason, int] = Field(default_factory=dict)
    list_read_at: str | None = None
    list_unread: str | None = Field(
        default=None, description="Why the list was not used; no ticket was read."
    )
    readings_owed: tuple[ModelReadingOwed, ...] = Field(
        default=(),
        description="Every requirement of a ticket that nothing but lab readings stops, sorted.",
    )
    run_verdict: ModelCloserRunVerdictResult | None = Field(
        default=None,
        description="node_closer_run_verdict_compute's answer on the run; None when the run did not ask.",
    )
    readings_owed_publish_error: str | None = Field(
        default=None,
        description="Why the run's list of owed readings could not be put on the bus; None when it was, "
        "when it was not sent at all, or when the run was recorded before it was published.",
    )
    readings_owed_not_sent_reason: str | None = Field(
        default=None,
        description="Why the run sent no list of owed readings on purpose: its plan was dry. Not a failure.",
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
