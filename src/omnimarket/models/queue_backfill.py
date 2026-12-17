# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared request and result models for the queue backfill nodes (OMN-27478)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelTicketFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str = ""
    state: str = "Backlog"
    collaborator: bool = False
    umbrella: bool = False


class ModelUnreadSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    reason: str


class ModelReadinessRed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    criterion: str
    environment: str
    # 0 cloud dev work of the teammates, 1 delegation, 2 process (RULING 2026-12-12T16:14:17Z).
    goal_rank: int = 2
    ticket: ModelTicketFact | None = None


class ModelRulingFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ts: str
    pending_ticket: ModelTicketFact | None = None
    mechanisms: list[str] = Field(default_factory=list)
    merged_pr: str | None = None


class ModelExceptionClass(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    seen: int
    has_mechanize_lane: bool = False


class ModelTrackerRow(BaseModel):
    """One row of the orchestrator's work tracker (label STALLED, DROPPED or other text)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    label: str
    ticket: ModelTicketFact
    has_open_pr: bool = False
    mac_only: bool = False
    next_step: str = ""


class ModelQueueBackfillRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unread_sources: list[ModelUnreadSource] = Field(default_factory=list)
    readiness_reds: list[ModelReadinessRed] = Field(default_factory=list)
    tracker_rows: list[ModelTrackerRow] = Field(default_factory=list)
    sprint_tickets: list[ModelTicketFact] = Field(default_factory=list)
    rulings: list[ModelRulingFact] = Field(default_factory=list)
    exception_classes: list[ModelExceptionClass] = Field(default_factory=list)
    live_claim_tickets: list[str] = Field(default_factory=list)
    queued_tickets: list[str] = Field(default_factory=list)


class ModelQueueLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    source: Literal["readiness", "tracker", "sprint", "ruling", "exception"]
    ticket: str
    text: str

    @property
    def tsv(self) -> str:
        return "\t".join((self.lane, self.source, self.ticket, self.text))


class ModelSkipped(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    reason: str


class ModelQueueBackfillResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: list[ModelQueueLine]
    skipped: list[ModelSkipped]
    unread_lines: list[str]
    queue_empty_line: str | None
