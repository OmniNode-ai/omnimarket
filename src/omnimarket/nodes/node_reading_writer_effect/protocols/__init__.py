# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of node_reading_writer_effect: where ledger rows come from and where readings go."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_reading import (
    ModelLandingRequirements,
    ModelLandingSnapshot,
    ModelLedgerEvidenceRow,
)


class ModelLedgerQuery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    since: datetime
    until: datetime
    row_type: str
    lane: str | None = None
    term: str | None = None
    #: The correlation id of the run asking. The command route puts it on the wire (the reader's request requires one);
    #: a query without one is sent without one, and a reader that requires it refuses.
    correlation_id: str | None = None


class ModelLedgerRead(BaseModel):
    """Rows, or the reason they could not be read. An error is never an empty answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelLedgerEvidenceRow, ...] = ()
    error: str | None = None


class ModelAppendOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["accepted", "duplicate", "refused", "pending", "error"]
    message: str = Field(default="", max_length=2000)
    # What the append command itself said, handed through unjudged; only a command-backed appender fills them.
    receipt_status: str | None = None
    receipt_id: str | None = None
    reused_request_id: str | None = None
    receiver_text: str | None = Field(default=None, max_length=2000)
    captured_text: str = ""
    ended: Literal["exit", "time_limit", "not_started"] | None = None
    #: What the append command printed, its JSON receipt included, as received; empty when no answer came.
    receipt: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("accepted", "duplicate")


class ModelAppendRun(BaseModel):
    """What one run of the append command left: how it ended and what it printed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ended: Literal["exit", "time_limit", "not_started"]
    returncode: int | None = None
    failure: str = ""
    stdout: str | bytes | None = None
    stderr: str | bytes | None = None


class ModelLandingRead(BaseModel):
    """The landing snapshot, or the reason it could not be read. An error is never an empty queue."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot: ModelLandingSnapshot | None = None
    error: str | None = None


class ProtocolLandingSource(Protocol):
    """Read the pull request watcher against the landing goal's scope, as of ``now``."""

    def read(
        self, requirements: ModelLandingRequirements, now: datetime
    ) -> ModelLandingRead: ...


class ProtocolLedgerRowSource(Protocol):
    """Read ledger rows through the route the deployment configures."""

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead: ...


@runtime_checkable
class ProtocolLedgerBatchRowSource(ProtocolLedgerRowSource, Protocol):
    """A row source that answers many queries from one pass over the ledger (OMN-23081).

    The answers come back in the order of the queries and each holds what ``read`` of that query alone would hold.
    """

    def read_many(
        self, queries: Sequence[ModelLedgerQuery]
    ) -> tuple[ModelLedgerRead, ...]: ...


class ProtocolReadingAppender(Protocol):
    """Append reading rows. Redelivery under one request id must not write twice."""

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome: ...


__all__ = [
    "ModelAppendOutcome",
    "ModelAppendRun",
    "ModelLandingRead",
    "ModelLedgerQuery",
    "ModelLedgerRead",
    "ProtocolLandingSource",
    "ProtocolLedgerBatchRowSource",
    "ProtocolLedgerRowSource",
    "ProtocolReadingAppender",
]
