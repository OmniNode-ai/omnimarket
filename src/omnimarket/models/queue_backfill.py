# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared request and result models for the queue backfill nodes (OMN-27478)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from itertools import takewhile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_QUOTE_MARK = re.compile(r"^[>\s]*(?:-\s*\[[ xX]?\]\s*)?")


def criteria_fingerprint(criteria: Iterable[str]) -> str:
    """A digest of quoted criterion lines, blind to quote marks, checkboxes and white space; empty for none."""
    lines = [" ".join(_QUOTE_MARK.sub("", line).split()) for line in criteria]
    text = "\n".join(line for line in lines if line)
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def quoted_criteria(ticket: str, brief: str) -> list[str]:
    """The quoted lines under ``ticket-criteria: <ticket>`` in a brief."""
    lines = [line.strip() for line in brief.splitlines()]
    head = f"ticket-criteria: {ticket}"
    if head not in lines:
        return []
    return list(
        takewhile(lambda line: line.startswith(">"), lines[lines.index(head) + 1 :])
    )


class ModelEndedJob(BaseModel):
    """How one ended job under a line name ended, and the criterion text it read (OMN-28285)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ended_at: str
    #: Its rows carry ``rsd-check=NO-CHANGE`` or name no pr, head or hand-off.
    changed_nothing: bool
    #: ``criteria_fingerprint`` of the text it read; empty when that is not known.
    criteria_fingerprint: str = ""


class ModelTicketFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str = ""
    state: str = "Backlog"
    collaborator: bool = False
    umbrella: bool = False
    repo: str = ""
    fix_site: str = ""
    criteria: list[str] = Field(default_factory=list)
    # Labels one lane cannot show: quoted in the brief, left out of its ``proves:``.
    unprovable: list[str] = Field(default_factory=list)
    # A merged change already cites the ticket, so its line acknowledges it (OMN-28116).
    merged_change: bool = False
    # Ended jobs under this ticket's line names; none means no history was read.
    ended_jobs: list[ModelEndedJob] = Field(default_factory=list)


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


class ModelReadingAnswer(BaseModel):
    """The newest answer a reading lane gave for one ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    outcome: Literal["done", "blocked", "partial"]
    # A pull request merged after the answer was given.
    merged_since: bool = False


class ModelTrackerRow(BaseModel):
    """One row of the orchestrator's work tracker (label STALLED, DROPPED or other text)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    label: str
    ticket: ModelTicketFact
    has_open_pr: bool = False
    mac_only: bool = False
    # The pull request cell holds only merged or closed pull requests.
    prs_terminal: bool = False
    area: str = ""
    next_step: str = ""
    # The newest answer to the reading this row owes; None when none was given.
    reading_answer: Literal["done", "blocked", "partial"] | None = None
    merged_since_answer: bool = False


class ModelQueueHold(BaseModel):
    """One ticket kept for one driver: only a line whose name starts with ``lane_prefix`` may carry it (OMN-27720)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str = Field(pattern=r"^OMN-\d+$")
    lane_prefix: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    # What ends the hold, in words: the entry is removed from the setting then; nothing here reads it.
    end_condition: str = Field(min_length=1)


class ModelQueueHoldList(BaseModel):
    """The declared queue hold list: the settings store record ``lane_queue_hold_list``; no record holds nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    holds: tuple[ModelQueueHold, ...] = ()

    def refusal(self, ticket: str, lane: str) -> str | None:
        """Why ``lane`` may not carry ``ticket``, naming the entry; None when no entry holds it or its prefix allows it."""
        for hold in self.holds:
            if hold.ticket == ticket and not lane.startswith(hold.lane_prefix):
                return (
                    f"queue hold list entry ticket={hold.ticket} lane_prefix={hold.lane_prefix}: "
                    f"{hold.reason}; ends when {hold.end_condition}"
                )
        return None


class ModelQueueBackfillRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unread_sources: list[ModelUnreadSource] = Field(default_factory=list)
    readiness_reds: list[ModelReadinessRed] = Field(default_factory=list)
    tracker_rows: list[ModelTrackerRow] = Field(default_factory=list)
    sprint_tickets: list[ModelTicketFact] = Field(default_factory=list)
    # Ticket facts the tracker rows join on by ticket id.
    tickets: list[ModelTicketFact] = Field(default_factory=list)
    # Newest reading answers, joined to tracker rows by ticket id (the last one per ticket wins).
    reading_answers: list[ModelReadingAnswer] = Field(default_factory=list)
    rulings: list[ModelRulingFact] = Field(default_factory=list)
    exception_classes: list[ModelExceptionClass] = Field(default_factory=list)
    live_claim_tickets: list[str] = Field(default_factory=list)
    queued_tickets: list[str] = Field(default_factory=list)
    read_at: str = ""
    holds: tuple[ModelQueueHold, ...] = ()


class ModelQueueLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    source: Literal["readiness", "tracker", "sprint", "ruling", "exception"]
    ticket: str
    text: str
    repo: str = "-"
    # The brief cell lines; empty means the text alone. Joined by backslash and n in the file.
    brief: list[str] = Field(default_factory=list)

    @property
    def tsv(self) -> str:
        """The queue file's 7 columns: name, ticket, repo, lab, pr, brief, model."""
        brief = "\\n".join(self.brief or [self.text])
        return "\t".join(
            (self.lane, self.ticket, self.repo or "-", "lab", "-", brief, "sonnet")
        )


class ModelSkipped(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    reason: str
    row_id: str = ""
    detail: str = ""


class ModelQueueBackfillResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: list[ModelQueueLine]
    skipped: list[ModelSkipped]
    unread_lines: list[str]
    # NEEDS-CHILD-TICKET and CLOSE-ROW lines, printed once per row per run.
    printed_lines: list[str] = Field(default_factory=list)
    queue_empty_line: str | None
