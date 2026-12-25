# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the owed-criteria read (OMN-26961)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ModelMergedDelivery(BaseModel):
    """One merged change whose contract names what it delivers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    base: str
    ticket: str
    delivers: tuple[str, ...]
    #: Labels the contract binds as delivered by another change.
    delivered_elsewhere: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"


class ModelOwedCriteriaRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Every merged delivery of the window, oldest first, the settled ones included.
    merged: tuple[ModelMergedDelivery, ...]
    #: ``repo#number`` of the changes an earlier read settled.
    settled: frozenset[str] = frozenset()
    read_at: datetime
    max_ticket_reads: int
    budget_seconds: float
    #: The host cell of each line.
    line_host: str


class ModelOwedLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    change: str
    ticket: str
    lane: str
    missing: tuple[str, ...]
    #: The queue line's text, the input of the queue's own load.
    raw: str


class ModelOwedCriteriaResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[ModelOwedLine, ...] = ()
    #: Changes read in full that owe nothing.
    nothing_owed: tuple[str, ...] = ()
    #: Tickets that could not be read; their changes are read again next pass.
    unread: tuple[str, ...] = ()
