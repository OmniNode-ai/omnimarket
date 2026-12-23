# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the standup milestone reading (OMN-26999)."""

from pydantic import BaseModel, ConfigDict, Field


class ModelLedgerReading(BaseModel):
    """What the caller's ledger reader printed for the newest RULING rows naming the milestone's key."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    code: int = 0
    out: str = ""
    error: str = ""


class ModelRsdVersionsRowSettings(BaseModel):
    """The contract's ``rsd_versions_row`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    max_age_hours: float = Field(gt=0)
    row_lane: str = Field(min_length=1)
    read_timeout_seconds: int = Field(gt=0)


class ModelStandupMilestoneRequest(BaseModel):
    """Read the milestone setting and run its checks.

    ``overlay`` is a path, else the setting is found under the overlay roots in ``env``. ``board_probes`` is the beta
    board's published probe states the caller read. ``merged_by_ticket`` and ``merged_total`` are the merged changes of
    the window by the ticket their titles cite, and all of them. ``pr_readings`` are the live states of the pull
    requests a draft would name under Still blocked, as the caller read them from the PR watcher's state.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    overlay: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    now: str | None = None
    board_probes: dict[str, object] = Field(default_factory=dict)
    ledger_rulings: ModelLedgerReading | None = None
    ledger_reader: list[str] = Field(default_factory=list)
    merged_by_ticket: dict[str, int] = Field(default_factory=dict)
    merged_total: int = 0
    pr_readings: list[dict[str, object]] = Field(default_factory=list)


class ModelStandupMilestoneResult(BaseModel):
    """The P0 list the people decided, the current milestone, the work linked to it, the blockers' live state, the errors and the lines."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    p0: dict[str, object] = Field(default_factory=dict)
    current_milestone: dict[str, object]
    milestone_work: dict[str, object]
    blockers: list[dict[str, object]]
    errors: list[str]
    lines: list[str]
