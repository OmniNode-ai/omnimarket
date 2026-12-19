# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the lane result sweep (OMN-22967): one verdict per lane receipt.

A lane receipt is read from the lane's TERMINAL row. The row's ``outcome`` cell is what the lane
(or the hand-off) claimed; ``lane_result`` / ``result``, ``blocker`` and ``engine_rc`` are what the
lane actually returned. The sweep classifies by the worse of the two, so a hand-off that
stopped on a blocker reads blocked and is never counted done.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict


class EnumLaneResultClass(StrEnum):
    """What a lane's receipt really was, after the claimed outcome is checked against its result."""

    DONE = "done"
    HANDED_OFF = "handed-off"
    SKIPPED_OWNED = "skipped-owned"
    PARTIAL = "partial"
    BLOCKED = "blocked"
    FAILED = "failed"
    UNKNOWN = "unknown"

    @property
    def severity(self) -> int:
        """Higher is worse; a receipt takes the worst class any of its signals gives."""
        return _SEVERITY[self]

    @property
    def needs_action(self) -> bool:
        """A class that is not a clean finish needs an action row or a valid park."""
        return self not in (
            EnumLaneResultClass.DONE,
            EnumLaneResultClass.HANDED_OFF,
            EnumLaneResultClass.SKIPPED_OWNED,
        )


_SEVERITY = {
    EnumLaneResultClass.DONE: 0,
    EnumLaneResultClass.HANDED_OFF: 1,
    EnumLaneResultClass.SKIPPED_OWNED: 2,
    EnumLaneResultClass.UNKNOWN: 3,
    EnumLaneResultClass.PARTIAL: 4,
    EnumLaneResultClass.FAILED: 5,
    EnumLaneResultClass.BLOCKED: 6,
}


class EnumSweepState(StrEnum):
    """Where one receipt stands against the one-hour rule."""

    CLEAR = "clear"  # a clean finish: classified, nothing to act on
    ACTED = "acted"  # an action row exists
    PARKED = "parked"  # a valid, unexpired park exists
    PENDING = "pending"  # classified, still inside the hour
    NO_ACTION_AT_ONE_HOUR = (
        "no-action-at-one-hour"  # class row, no action, no valid park
    )
    PARK_EXPIRED = "park-expired"  # a park exists and its review_by has passed
    UNCLASSIFIED_LATE = "unclassified-late"  # no class row until after the hour

    @property
    def fails(self) -> bool:
        return self in (
            EnumSweepState.NO_ACTION_AT_ONE_HOUR,
            EnumSweepState.PARK_EXPIRED,
            EnumSweepState.UNCLASSIFIED_LATE,
        )


class ModelLaneReceipt(BaseModel):
    """One lane's TERMINAL as the sweep reads it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    ticket: str = ""
    finished_at: datetime
    #: The TERMINAL row's ``outcome`` cell: what was claimed.
    terminal_outcome: str = Field(min_length=1)
    #: The lane's own result (``lane_result`` or ``result`` cell), when the row carries it.
    result_outcome: str = ""
    blocker: str = ""
    engine_rc: int | None = None
    #: The pull request the TERMINAL names (``pr`` or ``handed-off`` cell), when it names one.
    pr: str = ""
    #: Free text the error rules read: the blocker, else the row's closing text.
    error_text: str = ""

    @property
    def receipt_key(self) -> str:
        return f"{self.lane}@{self.finished_at.strftime('%Y-%m-%dT%H:%M:%SZ')}"


class ModelLaneRunReceipt(BaseModel):
    """One lane's own run receipt file: what the runner recorded when the engine ended (OMN-27494)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    ticket: str = ""
    #: ``done`` or ``failed`` once the engine ended; anything else is not a finished run.
    status: str
    #: The engine's exit code; ``None`` when the receipt does not carry one.
    exit_code: int | None = None
    run_id: str = ""


class ModelReceiptVerdict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ticket: str
    receipt_key: str
    terminal_outcome: str
    effective_class: EnumLaneResultClass
    state: EnumSweepState
    class_key: str = ""
    rule_id: str = ""
    reasons: tuple[str, ...] = ()
    #: The action the ledger already holds for this receipt (OMN-22965): successor-claim,
    #: handed-off or ticket-done, with the lane and stamp of the row that shows it.
    act: str = ""
    cite: str = ""
    #: A triage row stands for this receipt, written now or by an earlier sweep.
    triaged: bool = False


class ModelLaneResultSweepCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: Receipts finished at or after this time are swept.
    since: datetime
    #: Append the class, action and reading rows; false only reads and judges.
    write: bool = False


class ModelLaneResultSweepResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    status: str  # "completed" | "failed"
    verdict: EnumReadingVerdict | None = None
    outcome: EnumReadingOutcome | None = None
    reasons: tuple[str, ...] = ()
    verdicts: tuple[ModelReceiptVerdict, ...] = ()
    rows_written: tuple[str, ...] = ()
    #: Receipts that needed a triage row and got none because ``max_open_triage`` was reached.
    triage_over: int = 0
    #: Lanes a finished receipt shows with an open CLAIM and no TERMINAL (OMN-27494): the closing
    #: TERMINAL rows a writing run would append, counted by a read-only run.
    would_close: tuple[str, ...] = ()
    #: Lanes whose closing TERMINAL this run appended.
    closed: tuple[str, ...] = ()
    #: Lanes whose CLAIM this run closed for silence (OMN-27818).
    silence_closed: tuple[str, ...] = ()
    #: Silent CLAIMs with no TERMINAL still open after this run (the ones the cap left, or all, read-only).
    silence_remaining: int = 0
    failure: str = ""


__all__ = [
    "EnumLaneResultClass",
    "EnumSweepState",
    "ModelLaneReceipt",
    "ModelLaneResultSweepCommand",
    "ModelLaneResultSweepResult",
    "ModelLaneRunReceipt",
    "ModelReceiptVerdict",
]
