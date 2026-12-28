# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_placer_row_reducer: one queue line, one event, the decision."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum, auto

from pydantic import BaseModel, ConfigDict, Field


class Phase(StrEnum):
    """One closed set of the protocol."""

    OPEN = "open"
    LEASED = "leased"
    IN_REVIEW = "in_review"
    DONE = "done"
    WITHDRAWN = "withdrawn"


class LeaseAnswer(StrEnum):
    """One closed set of the protocol."""

    LIVE = "live"
    ENDED = "ended"


class SlotReading(StrEnum):
    """One closed set of the protocol."""

    FREE = "free"
    TAKEN = "taken"
    REVOKED = "revoked"
    UNREADABLE = "unreadable"


class Outcome(StrEnum):
    """One closed set of the protocol."""

    OK = "ok"
    FAILED = "failed"
    REFUSED = "refused"


class Provenance(StrEnum):
    """One closed set of the protocol."""

    BEFORE_SEND = "before_send"
    WRAPPER_ANSWER = "wrapper_answer"
    PLACEMENT_VERDICT = "placement_verdict"
    TARGET_RECEIPT = "target_receipt"
    TARGET_READING = "target_reading"


class Verdict(StrEnum):
    """One closed set of the protocol."""

    COMPLETE = "complete"
    REFUSE = "refuse"
    WITHDRAW = "withdraw"
    REPLACE = "replace"
    REOPEN = "reopen"


class RevocationCause(StrEnum):
    """One closed set of the protocol."""

    SUCCESSOR = "successor"
    LONGEST_AGE = "longest_age"


class HoldReason(StrEnum):
    """One closed set of the protocol."""

    LEASE_LAPSED = "lease_lapsed"
    ATTEMPTS_USED = "attempts_used"
    READ_ABSENT = "read_absent"


class IntentKind(StrEnum):
    """One closed set of the protocol."""

    WRITE_ROW = "write_row"
    REVOKE_SLOT = "revoke_slot"
    OPEN_PENDING = "open_pending"
    NAME_HELD = "name_held"


class Reason(StrEnum):
    """One closed set of the protocol."""

    APPLIED = "applied"
    NO_CHANGE = "no_change"
    INVALID_ROW = "invalid_row"
    INVALID_EVENT = "invalid_event"
    NO_EVIDENCE = "no_evidence"
    WRONG_PHASE = "wrong_phase"
    NO_MARK = "no_mark"
    NO_GRANT = "no_grant"
    ALREADY_MARKED = "already_marked"
    ALREADY_CONSUMED = "already_consumed"
    STALE = "stale"
    WRONG_IDENTITY = "wrong_identity"
    LEASE_HELD = "lease_held"
    LEASE_ENDED = "lease_ended"
    UNDECIDED = "undecided"
    MARK_CURRENT = "mark_current"


class EventKind(StrEnum):
    """One closed set of the protocol."""

    LEASE_ASKED = "lease_asked"
    REVIEW_LEASE_ASKED = "review_lease_asked"
    LEASE_RENEWED = "lease_renewed"
    LEASE_LAPSED = "lease_lapsed"
    MARKED = "marked"
    CONSUME_ASKED = "consume_asked"
    HANDED_BACK = "handed_back"
    RELEASE_ASKED = "release_asked"
    RESET_ASKED = "reset_asked"
    READ_ABSENT = "read_absent"
    SEEN_RUNNING = "seen_running"
    RECEIPT_READ = "receipt_read"
    SLOT_REVOKED = "slot_revoked"
    REVOCATION_DUE = "revocation_due"
    TARGET_UNREADABLE = "target_unreadable"
    TEXT_ACCEPTED = "text_accepted"
    TEXT_REJECTED = "text_rejected"
    TEXT_DERIVED = "text_derived"
    VERDICT = "verdict"
    AUDITED_EXIT = "audited_exit"
    WRAPPER_ANSWERED = "wrapper_answered"
    PLACEMENT_VERDICT = "placement_verdict"


class AssignmentField(StrEnum):
    """The fields of an assignment that a refusal names, in the order in which they are compared."""

    REPOSITORY = auto()
    COMMIT = auto()
    BRIEF_DIGEST = auto()
    TICKET = auto()
    ARM = auto()
    CRITERIA = auto()
    HOST = auto()
    ATTEMPT = auto()


class AssignmentFacts(BaseModel):
    """What the assignment says about the job. A part left out is None, and the refusal names it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str | None = None
    commit: str | None = None
    brief_digest: str | None = None
    ticket: str | None = None
    arm: str | None = None
    criteria: tuple[str, ...] | None = None
    host: str | None = None


class TextRevision(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    digest: str


class Assignment(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    grant_id: str
    lease_number: int
    attempt: int
    revision: int
    text_digest: str
    send_number: int
    assignment_digest: str
    facts: AssignmentFacts | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class StartSeen(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seen_at: datetime
    provenance: Provenance


class Hold(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    first_held_at: datetime
    reason: HoldReason


class PlacerRow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_key: str
    phase: Phase
    holder: str | None
    lease_number: int
    accepted: TextRevision
    pending: TextRevision | None
    send_number: int
    attempt: int
    attempts_allowed: int
    assignment: Assignment | None
    consumed: bool
    start_seen: StartSeen | None
    hold: Hold | None
    exit_recorded: bool = Field(default=False, exclude_if=lambda value: not value)


class RunIdentity(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_key: str
    grant_id: str
    send_number: int
    attempt: int
    revision: int
    lease_number: int
    text_digest: str
    assignment_digest: str
    facts: AssignmentFacts | None = None


class PlacerRowEvent(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EventKind
    at: datetime
    provenance: Provenance | None = None
    holder: str | None = None
    lease_number: int | None = None
    grant_id: str | None = None
    assignment_digest: str | None = None
    lease: LeaseAnswer | None = None
    slot: SlotReading | None = None
    outcome: Outcome | None = None
    run: RunIdentity | None = None
    text: TextRevision | None = None
    source_number: int | None = None
    verdict: Verdict | None = None
    read_revision: int | None = None
    read_send_number: int | None = None
    no_process: bool | None = None
    cause: RevocationCause | None = None
    facts: AssignmentFacts | None = None


class PlacerIntent(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: IntentKind
    row_version: str | None = None
    accepted_number: int | None = None
    send_number: int | None = None
    grant_id: str | None = None
    text_number: int | None = None
    text_digest: str | None = None
    first_held_at: datetime | None = None
    hold_reason: HoldReason | None = None


class PlacerStep(BaseModel):
    """What one event's function answers: the row after it and the one reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row: PlacerRow
    reason: Reason


class ModelPlacerRowRequest(BaseModel):
    """One queue line, the version it was read at, and one event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row: PlacerRow
    row_version: str
    event: PlacerRowEvent


class ModelPlacerRowDecision(BaseModel):
    """The new row, the intents, the one reason and, when a field of the assignment is why, that field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row: PlacerRow
    intents: tuple[PlacerIntent, ...]
    reason: Reason
    field: AssignmentField | None = None
