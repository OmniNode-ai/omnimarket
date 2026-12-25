# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and result of the node that writes the Linear snapshot, its sidecar and the page it reads.

The file's own shape is shared with its readers and lives in ``omnimarket.models.model_linear_snapshot``.
"""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from omnimarket.models.model_linear_snapshot import NonEmpty, TicketId

SNAPSHOT_SCHEMA = "omni.linear-snapshot/1"


class ModelLinearSnapshotRequest(BaseModel):
    """One write: the directory to write into and the UTC date in the file name (``None``: today)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    out_dir: NonEmpty
    date: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")] | None = (
        None
    )
    page_size: int = Field(default=100, ge=1, le=250)
    #: A full read that reaches this limit with a next page still open is written as a ``partial`` snapshot, never lost.
    max_pages: int = Field(default=400, ge=1)
    #: Longest total wait on Linear's rate limit in one run; a Retry-After past what is left ends the wait at once.
    backoff_budget_s: float = Field(default=1500.0, ge=0)
    #: A refused read keeps the last good snapshot and exits 0 while it is younger than this; older is a failure.
    max_stale_s: int = Field(default=21600, ge=0)
    #: A read with a page that failed keeps the last good file this long (two days, so yesterday's file serves today).
    max_stale_page_s: int = Field(default=172800, ge=0)
    #: The open list is rebuilt by a full read once this old, so a deleted or archived issue cannot linger.
    full_read_every_s: int = Field(default=86400, ge=1)
    #: Each incremental read starts this far before the last good read, so an update racing it is read twice, never missed.
    overlap_s: int = Field(default=600, ge=0)
    #: How many levels of ``parent`` each issue's query selects, so a chain through an unassigned or closed ancestor reads.
    ancestor_depth: int = Field(default=6, ge=0, le=8)


class ModelLinearSnapshotResult(BaseModel):
    """What the write did: counts only, never ticket text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["written", "partial", "stale", "failed"]
    path: str
    issue_count: int = Field(ge=0)
    with_description: int = Field(ge=0)
    reason: str = ""
    #: ``full`` or ``incremental`` for a write; empty when nothing was read.
    mode: str = ""
    #: Seconds since the last good read, set on ``stale`` (the kept snapshot's age) and 0 on ``written``.
    age_s: int | None = Field(default=None, ge=0)
    #: Pages the read followed; on ``partial`` it equals the declared limit and the reason says why the read stopped.
    pages_read: int = Field(default=0, ge=0)


class ModelLinearSnapshotState(BaseModel):
    """The sidecar beside the snapshot: when it was last read well, and what the last attempt did."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_id: Literal["omni.linear-snapshot-state/1"] = Field(
        default="omni.linear-snapshot-state/1", alias="schema"
    )
    last_good_read_at: NonEmpty
    last_full_read_at: NonEmpty
    last_attempt_at: NonEmpty
    last_attempt_status: Literal["written", "partial", "stale", "failed"]
    last_attempt_reason: str = ""
    age_s: int = Field(default=0, ge=0, strict=True)

    @model_validator(mode="after")
    def check_dates(self) -> ModelLinearSnapshotState:
        for value in (
            self.last_full_read_at,
            self.last_good_read_at,
            self.last_attempt_at,
        ):
            if datetime.fromisoformat(value).tzinfo is None:
                raise ValueError("Snapshot observations must include a timezone")
        return self


class ModelChangeActor(BaseModel):
    id: NonEmpty


class ModelLinearPageInfo(BaseModel):
    has_next_page: bool = Field(alias="hasNextPage")
    end_cursor: str | None = Field(default=None, alias="endCursor")


class ModelLinearPageIssues(BaseModel):
    nodes: list[dict[str, Any]]
    page_info: ModelLinearPageInfo = Field(alias="pageInfo")


class ModelLinearPage(BaseModel):
    viewer: ModelChangeActor
    issues: ModelLinearPageIssues

    def check_rows(
        self,
        ids: set[str],
        prior: dict[str, str] | None,
        closed: frozenset[str],
    ) -> None:
        """Full reads prove ownership. Changes can revoke it only with a current observation."""
        for row in self.issues.nodes:
            item = ModelChangeIdentity.model_validate(row, strict=True)
            if item.identifier in ids:
                raise ValueError("repeated issue within a read")
            ids.add(item.identifier)
            if item.assignee and item.assignee.id != row["assignee"]["id"]:
                raise ValueError("invalid assignee id")
            if item.state.type != row["state"]["type"]:
                raise ValueError("invalid state type")
            if prior is None:
                if (
                    not item.assignee
                    or item.assignee.id != self.viewer.id
                    or item.state.type in closed
                    or item.archived_at
                ):
                    raise ValueError("full query returned an issue outside its filter")
            else:
                item.check_change(prior.get(item.identifier))


class ModelChangeState(BaseModel):
    type: NonEmpty


class ModelChangeIdentity(BaseModel):
    """A null assignee is a real update. Missing ownership facts make this page incomplete."""

    identifier: TicketId
    assignee: ModelChangeActor | None
    state: ModelChangeState
    updated_at: str = Field(alias="updatedAt")
    archived_at: str | None = Field(default=None, alias="archivedAt")

    def check_change(self, previous: str | None) -> None:
        # Only SnapshotChanges selects archivedAt. Missing is different from null.
        if "archived_at" not in self.model_fields_set:
            raise ValueError("change missing archive status")
        if previous is not None:
            known = datetime.fromisoformat(previous)
            if known.tzinfo is None or datetime.fromisoformat(self.updated_at) < known:
                raise ValueError("change precedes observed issue")

    @field_validator("updated_at", "archived_at")
    @classmethod
    def check_timestamp(cls, value: str | None) -> str | None:
        if value is not None and datetime.fromisoformat(value).tzinfo is None:
            raise ValueError("Issue timestamps must include a timezone")
        return value


class ModelGenerationProof(BaseModel):
    """Only the exact recorded bytes may be used together."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    state: str = Field(pattern=r"^[a-f0-9]{64}$")
    payload: str = Field(pattern=r"^[a-f0-9]{64}$")

    @classmethod
    def from_bytes(cls, state: bytes, payload: bytes) -> ModelGenerationProof:
        return cls(state=sha256(state).hexdigest(), payload=sha256(payload).hexdigest())
