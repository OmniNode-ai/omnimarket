# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and answer of the database work ledger read node (OMN-20738).

Shared so a reader moving off the markdown file (and its shadow comparison)
builds the request and reads the answer without importing the node's package.
Every answer carries its freshness (newest row stamp and projection time) and
the parity status of the UTC days its window covers, so a reader can tell a
difference caused by a row the database lacks from a difference in logic.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from omnimarket.models.work_ledger_query.model_work_ledger_latest import (
    EnumWorkLedgerLatestSubject,
    ModelWorkLedgerLatestEntry,
)
from omnimarket.models.work_ledger_query.model_work_ledger_refusal import (
    ModelWorkLedgerFullReadRefusal,
    ModelWorkLedgerRefusal,
    ModelWorkLedgerRowBoundRefusal,
    ModelWorkLedgerStateRefusal,
    ModelWorkLedgerWindowBoundRefusal,
)

_LANE = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"
_TICKET = r"^OMN-\d+$"
_PR = r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?#\d+$"
#: A sender is a token of these characters; anything else (a space, a newline, a control character) is
#: replaced, so a sender can never split or forge a log line (OMN-27953).
_SENDER_UNSAFE = re.compile(r"[^A-Za-z0-9_.:/@-]")
MAX_SENDER_CHARS = 128


class EnumWorkLedgerQueryKind(StrEnum):
    """What the node answers. Each mirrors one read of the markdown ledger."""

    ROWS = "rows"
    OPEN_CLAIMS = "open-claims"
    HOLDS = "holds"
    INBOX = "inbox"
    NEWEST_PER_LANE = "newest-per-lane"
    RULINGS = "rulings"
    OPEN_RULINGS = "open-rulings"
    LATEST_STATE = "latest-state"
    # Two window reads answered on the point lane from the store's narrowed rows (OMN-27896): catchup's
    # digest lines of a window, and pause_check's pause rows plus the rows naming one repository.
    WINDOW_DIGEST = "window-digest"
    REPO_ROWS = "repo-rows"
    # The rows stored since ``since`` whose stored time is more than ``stored_delay_over_seconds``
    # after their own stamp, counted per writer (OMN-24400).
    LATE_ROWS = "late-rows"


#: The queries answered from ``work_ledger_state`` (OMN-21948): a page of the
#: open set, never a fold of rows.
POINT_QUERY_KINDS = frozenset(
    {
        EnumWorkLedgerQueryKind.HOLDS,
        EnumWorkLedgerQueryKind.INBOX,
        EnumWorkLedgerQueryKind.OPEN_CLAIMS,
        EnumWorkLedgerQueryKind.OPEN_RULINGS,
    }
)
#: The window reads the point lane answers from the store's narrowed rows (OMN-27896): a window of at most
#: WINDOW_POINT_MAX_HOURS. A window-digest is one answer; a repo-rows read is paged by the rows keyset cursor.
WINDOW_POINT_KINDS = frozenset(
    {EnumWorkLedgerQueryKind.WINDOW_DIGEST, EnumWorkLedgerQueryKind.REPO_ROWS}
)
WINDOW_POINT_MAX_HOURS = 72
#: A point query page holds this many entities unless the request names a size.
DEFAULT_POINT_PAGE_SIZE = 500
MAX_POINT_PAGE_SIZE = 5000


class EnumWorkLedgerParityStatus(StrEnum):
    """The window's parity, from the daily parity receipts the ledger holds."""

    EXACT = "exact"
    NOT_EXACT = "not-exact"
    UNMEASURED = "unmeasured"


class ModelWorkLedgerHistoryRange(BaseModel):
    """An explicit ledger sequence interval, including its expected sources.

    Bounds must come from the caller's sealed acquisition manifest. Completeness
    applies to this interval, never to unspecified retained history or archives.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_id: str = Field(min_length=1)
    first_seq: int = Field(ge=1)
    last_seq: int = Field(ge=1)
    sources: tuple[Annotated[str, Field(min_length=1)], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered(self) -> ModelWorkLedgerHistoryRange:
        if self.last_seq < self.first_seq:
            raise ValueError("last_seq must be at least first_seq")
        if len(set(self.sources)) != len(self.sources):
            raise ValueError("history sources must be unique")
        return self


class ModelWorkLedgerCompleteness(BaseModel):
    """Source coverage before discovery filters, with explicit uncertainty."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["complete", "incomplete"]
    reasons: tuple[str, ...] = ()
    first_seq: int
    last_seq: int
    cutoff: AwareDatetime
    sources: tuple[str, ...]
    rows_read: int
    source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    contract_version: Literal["work-ledger-history/1"] = "work-ledger-history/1"
    time_basis: Literal["database-ingest"] = "database-ingest"
    sequence_basis: Literal["ledger_seq"] = "ledger_seq"


class ModelWorkLedgerQueryRequest(BaseModel):
    """One question over the database ledger, bounded by a row_ts window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    query: EnumWorkLedgerQueryKind
    since: datetime | None = None
    until: datetime | None = None
    now: datetime | None = None
    lane: str | None = Field(default=None, pattern=_LANE)
    lanes: tuple[Annotated[str, Field(pattern=_LANE)], ...] = ()
    ticket: str | None = Field(default=None, pattern=_TICKET)
    pr: str | None = Field(default=None, pattern=_PR)
    kinds: tuple[str, ...] = ()
    row_ref: str | None = None
    term: str | None = Field(default=None, min_length=1)
    repo: str | None = None
    surface: str | None = None
    to: str | None = Field(default=None, pattern=_LANE)
    claims_since: str | None = None
    limit: int | None = Field(default=None, ge=1)
    # The explicit full read: no default time window and no default count cap. Without it a rows
    # read is bounded (the overlay's or the contract's window and count).
    full: bool = False
    principal: str | None = Field(default=None, min_length=1)
    run: str | None = Field(default=None, min_length=1)
    history: ModelWorkLedgerHistoryRange | None = None
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)
    page_size: int | None = Field(default=None, ge=1, le=MAX_POINT_PAGE_SIZE)
    # The instant the caller stops waiting (OMN-26609). A request read at or after it is not worked:
    # the answerer returns a typed ``deadline_expired`` error answer and touches no store, so a burst
    # of requests whose callers timed out cannot become a backlog that every new read waits behind.
    # Absent means no deadline, and the request is worked whatever its age.
    deadline: AwareDatetime | None = None
    # A paged rows answer carries lines and no typed rows; a point answer carries lines and no typed
    # entities (OMN-27756). The reader prints lines only.
    lines_only: bool = False
    # late-rows only: a row counts when ingested_at minus row_ts is over this many seconds.
    # Left out of a dump when unset: a query node on an older model refuses an unknown key, even a null one.
    stored_delay_over_seconds: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        exclude_if=lambda value: value is None,
    )
    # latest-state (OMN-23606): which kind of subject to read (a lane or a ticket), the tickets to read
    # (``tickets``; a lane filter is ``lanes``), and the row types (``kinds``) and the newest-at start
    # (``since``) the entries are narrowed to.
    subject_kind: EnumWorkLedgerLatestSubject | None = None
    tickets: tuple[Annotated[str, Field(pattern=_TICKET)], ...] = ()
    # Request expiry (OMN-26433): when the caller sent the request, and how long it waits for the
    # answer. The node drops a request older than its bound and publishes no answer for it. A request
    # with a send time and no bound takes the contract's work_ledger_query.request_expiry default; a
    # request with no send time cannot be aged and is answered as before.
    requested_at: AwareDatetime | None = None
    max_age_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # Who asked (OMN-27953): the caller's lane or unit name, stamped by the shared client from its
    # environment. It only labels the member's counting line, so a request that names a sender no
    # different from one that names none: a sender that is not a bounded token is cut to one, and one
    # with nothing left is read as absent, never refused.
    sender: str | None = None

    @field_validator("sender", mode="before")
    @classmethod
    def _sender_token(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("sender is a string")
        token = _SENDER_UNSAFE.sub("_", value.strip())[:MAX_SENDER_CHARS]
        return token or None

    @model_validator(mode="after")
    def _history_boundary(self) -> ModelWorkLedgerQueryRequest:
        if self.query is EnumWorkLedgerQueryKind.LATE_ROWS:
            if self.since is None or self.stored_delay_over_seconds is None:
                raise ValueError(
                    "a late-rows read names its since and stored_delay_over_seconds"
                )
        elif self.stored_delay_over_seconds is not None:
            raise ValueError("stored_delay_over_seconds applies to late-rows only")
        if self.query is EnumWorkLedgerQueryKind.OPEN_RULINGS:
            # Three forms (OMN-18645): a ticket's open rulings; the rulings since a lane's newest
            # CLAIM (``lane``, optionally an earlier ``since``); the ruling at one key (``row_ref``).
            forms = (
                self.ticket is not None,
                self.lane is not None,
                self.row_ref is not None,
            )
            if sum(forms) != 1:
                raise ValueError(
                    "open-rulings names exactly one of a ticket, a lane or a row_ref"
                )
        if self.query in WINDOW_POINT_KINDS:
            if self.since is None:
                raise ValueError(f"a {self.query.value} read names its since")
            if self.history is not None or (
                self.cursor is not None
                and self.query is not EnumWorkLedgerQueryKind.REPO_ROWS
            ):
                raise ValueError(f"a {self.query.value} read is one answer of a window")
        if self.query is EnumWorkLedgerQueryKind.REPO_ROWS and not self.repo:
            raise ValueError("a repo-rows read names its repo")
        if self.query is EnumWorkLedgerQueryKind.INBOX and not (
            self.lane or self.lanes
        ):
            raise ValueError("inbox requires a lane or lanes")
        if (
            self.query
            in (EnumWorkLedgerQueryKind.HOLDS, EnumWorkLedgerQueryKind.OPEN_CLAIMS)
            and self.since is not None
        ):
            raise ValueError(
                "since narrows a rows, inbox, latest-state or open-rulings lane read; "
                "an open-claims read names claims_since"
            )
        if self.query is not EnumWorkLedgerQueryKind.LATEST_STATE and (
            self.subject_kind is not None or self.tickets
        ):
            raise ValueError("subject_kind and tickets apply to latest-state only")
        if (
            self.query is EnumWorkLedgerQueryKind.LATEST_STATE
            and self.history is not None
        ):
            raise ValueError("latest-state reads the state table, not a history range")
        paged_rows = (
            self.query is EnumWorkLedgerQueryKind.ROWS and self.page_size is not None
        )
        if self.lines_only and not (
            paged_rows
            or self.query in POINT_QUERY_KINDS
            or self.query in WINDOW_POINT_KINDS
        ):
            raise ValueError(
                "lines_only applies to a paged rows query or a point query only"
            )
        if (
            self.page_size is not None
            and self.query not in POINT_QUERY_KINDS
            and self.query not in WINDOW_POINT_KINDS
            and self.query
            not in {EnumWorkLedgerQueryKind.ROWS, EnumWorkLedgerQueryKind.LATEST_STATE}
        ):
            raise ValueError("page_size applies to the point queries and to rows only")
        if self.page_size is not None and self.history is not None:
            raise ValueError("history pages by ledger_seq, not page_size")
        if self.history is not None:
            if self.query is not EnumWorkLedgerQueryKind.ROWS:
                raise ValueError("history requires query=rows")
            if self.until is None:
                raise ValueError(
                    "history requires an explicit range and exclusive until"
                )
            if self.until.utcoffset() is None:
                raise ValueError("history until must carry a UTC offset")
            if self.since is not None:
                raise ValueError("history uses sequence bounds, not writer timestamps")
        elif self.run is not None:
            raise ValueError("run requires a history range")
        elif (
            self.cursor is not None
            and self.query not in POINT_QUERY_KINDS
            and self.query is not EnumWorkLedgerQueryKind.LATEST_STATE
            and self.query is not EnumWorkLedgerQueryKind.REPO_ROWS
            and not paged_rows
        ):
            raise ValueError("cursor requires a history range or a paged query")
        return self


class ModelWorkLedgerRowRecord(BaseModel):
    """One database row. ``text`` is the row's first line, the line a markdown
    reader matches; ``raw_row`` is the whole row with any continuation lines."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    row_ts: datetime
    row_type: str
    row_lane: str | None = None
    text: str
    raw_row: str
    source: str
    projected_at: datetime | None = None
    ledger_seq: int | None = Field(default=None, ge=1)
    legacy_ordinal: int | None = Field(default=None, ge=1)
    ingested_at: AwareDatetime | None = None


class ModelWorkLedgerOpenClaim(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    claim: ModelWorkLedgerRowRecord
    ticket: str
    # The CLAIM row's own ``pr=`` and ``plan=`` cells (first word), ``none`` when it has none.
    pr: str = "none"
    plan: str = "none"
    newest_row_stamp: str
    newest_row_kind: str
    rows: int
    host: str
    run: str
    leases: tuple[str, ...]


class ModelWorkLedgerHoldInForce(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hold_id: str
    by: str
    to: str | None = None
    repo: str | None = None
    pr: str | None = None
    surface: str | None = None
    until: str | None = None
    freed: tuple[str, ...] = ()
    row: ModelWorkLedgerRowRecord


class ModelWorkLedgerHoldCounts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    checked: int = 0
    released: int = 0
    expired: int = 0
    legacy_no_id: int = 0


class EnumWorkLedgerPromiseState(StrEnum):
    """Where an open MSG that carries a due time or a condition stands (OMN-27483)."""

    OVERDUE = "overdue"
    PENDING = "pending"
    CONDITIONAL = "conditional"


class ModelWorkLedgerInboxEntry(BaseModel):
    """One open inbox row. The promise fields are set for a MSG carrying ``due=``, ``after=`` or
    ``until=``, and are left out of a dump when unset, so a plain entry keeps the shape a reader on an
    older model accepts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row: ModelWorkLedgerRowRecord
    needs_action: bool
    due: str | None = Field(default=None, exclude_if=lambda value: value is None)
    overdue: bool = Field(default=False, exclude_if=lambda value: value is False)
    promise: EnumWorkLedgerPromiseState | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The cell that makes the entry conditional (``after=...``, ``until=...``, or a ``due=`` that is no
    # zoned time). It is listed, never evaluated here.
    condition: str | None = Field(default=None, exclude_if=lambda value: value is None)


class ModelWorkLedgerInbox(BaseModel):
    """MSG rows without an ACK and HOLD rows without a RELEASE, for one lane."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    entries: tuple[ModelWorkLedgerInboxEntry, ...]


class ModelWorkLedgerFreshness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    newest_row_ts: datetime | None
    newest_projected_at: datetime | None
    rows_read: int


class ModelWorkLedgerParityDay(BaseModel):
    """The newest daily parity receipt for one UTC day, or none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    day: str
    exact: bool | None
    missing: int | None = None
    extra: int | None = None
    receipt_row_id: str | None = None
    exact_kinds: dict[str, bool] = Field(default_factory=dict)


class ModelWorkLedgerParity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumWorkLedgerParityStatus
    days: tuple[ModelWorkLedgerParityDay, ...]


class ModelWorkLedgerLateWriter(BaseModel):
    """One writer's rows that were stored too long after their own stamp (OMN-24400)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The row's ``principal=`` cell, else its ``host=`` cell, else ``unnamed``.
    writer: str
    rows: int = Field(ge=1)
    max_delay_seconds: float


class ModelWorkLedgerQueryResult(BaseModel):
    """The answer. ``error`` set means the node could not read the database:
    no section is an answer then, and a caller must not read empty as none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    query: EnumWorkLedgerQueryKind
    window_since: datetime | None
    window_until: datetime
    matched: int = 0
    rows: tuple[ModelWorkLedgerRowRecord, ...] = ()
    open_claims: tuple[ModelWorkLedgerOpenClaim, ...] = ()
    holds: tuple[ModelWorkLedgerHoldInForce, ...] = ()
    hold_counts: ModelWorkLedgerHoldCounts | None = None
    inbox: tuple[ModelWorkLedgerInbox, ...] = ()
    freshness: ModelWorkLedgerFreshness | None = None
    parity: ModelWorkLedgerParity | None = None
    error: str | None = None
    completeness: ModelWorkLedgerCompleteness | None = None
    next_cursor: str | None = None
    # ``refused`` is a well-formed request whose answer would not fit under the
    # contract's answer bound: ``refusal`` names the bound and the bounded form,
    # and no section is filled. It is a terminal answer, never a raised error.
    # A direct ruling lookup whose table or index is missing refuses with ``missing_state`` (OMN-18645).
    refusal: (
        Annotated[
            ModelWorkLedgerRefusal
            | ModelWorkLedgerStateRefusal
            | ModelWorkLedgerFullReadRefusal
            | ModelWorkLedgerRowBoundRefusal
            | ModelWorkLedgerWindowBoundRefusal,
            Field(discriminator="code"),
        ]
        | None
    ) = None
    # A point query (OMN-21948) answers from work_ledger_state: ``status`` is
    # ``error`` exactly when ``error`` is set, ``page_size`` is the page it was
    # cut to, ``watermark`` is the newest ``projected_at`` of the state table
    # the page was read at, and ``lines`` are the onex-ledger verb's own lines.
    status: Literal["ok", "error", "refused"] = "ok"
    page_size: int | None = None
    watermark: AwareDatetime | None = None
    lines: tuple[str, ...] = ()
    # A rows query with no since reads a bounded window (OMN-23541): ``bounded``
    # is True exactly when the answer was cut to ``until - window`` and
    # ``bounded_window_days`` is the window's days (the overlay's or the
    # contract's), so a caller can see the answer is not the whole table.
    bounded: bool = False
    bounded_window_days: int | None = None
    # A rows read with no limit, page_size or full flag is also cut to the newest
    # ``bounded_rows_limit`` rows (the overlay's default_rows_limit, else the contract's
    # rows_default_limit); ``truncated`` is True when rows matched beyond that, ``matched`` the count.
    bounded_rows_limit: int | None = None
    truncated: bool = False
    # latest-state (OMN-23606): one keyset page of newest-row-per-subject entries; ``watermark`` and
    # ``page_size`` and ``next_cursor`` are the point queries' own fields.
    latest: tuple[ModelWorkLedgerLatestEntry, ...] = ()
    # late-rows (OMN-24400): the late rows counted per writer, most rows first; ``matched`` is their
    # total. Left out of a dump when empty, so a reader on an older model accepts every other answer.
    late_writers: tuple[ModelWorkLedgerLateWriter, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )


__all__ = [
    "DEFAULT_POINT_PAGE_SIZE",
    "MAX_POINT_PAGE_SIZE",
    "POINT_QUERY_KINDS",
    "EnumWorkLedgerParityStatus",
    "EnumWorkLedgerPromiseState",
    "EnumWorkLedgerQueryKind",
    "ModelWorkLedgerCompleteness",
    "ModelWorkLedgerFreshness",
    "ModelWorkLedgerHistoryRange",
    "ModelWorkLedgerHoldCounts",
    "ModelWorkLedgerHoldInForce",
    "ModelWorkLedgerInbox",
    "ModelWorkLedgerInboxEntry",
    "ModelWorkLedgerLateWriter",
    "ModelWorkLedgerOpenClaim",
    "ModelWorkLedgerParity",
    "ModelWorkLedgerParityDay",
    "ModelWorkLedgerQueryRequest",
    "ModelWorkLedgerQueryResult",
    "ModelWorkLedgerRowRecord",
]
