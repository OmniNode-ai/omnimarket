# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's floor step: what one pass hands it, what it decides and what was done (OMN-28003 AC5)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.models.lane_settlement import ModelOpenClaim
from omnimarket.models.queue_backfill import (
    ModelEndedJob,
    ModelQueueBackfillRequest,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

#: The settings record that ``ModelFloorKeptOff`` reads.
KEPT_OFF_OVERLAY = "node_lane_fill_tick_effect_kept_off"

__all__ = [
    "KEPT_OFF_OVERLAY",
    "ModelFloorBackfillRequest",
    "ModelFloorBackfillResult",
    "ModelFloorBackfillSettings",
    "ModelFloorKeptOff",
    "ModelFloorPlan",
    "ModelFloorPlanRequest",
    "ModelFloorSnapshot",
    "ModelSiteCommit",
    "ModelSiteRepo",
]


class ModelFloorBackfillSettings(BaseModel):
    """The contract's ``floor_backfill``."""

    model_config = _FROZEN

    #: Passes in a row under the floor before the alarm is raised.
    alarm_after_passes: int = Field(ge=1)
    #: A ticket snapshot older than this is an unread source.
    snapshot_max_age_s: int = Field(ge=1)
    #: Directories, relative to ``OMNI_HOME``, whose child clones a site is derived in.
    site_roots: tuple[str, ...]
    #: Clones whose name starts with one of these hold no fix sites.
    site_skip_prefixes: tuple[str, ...] = ()
    #: Files listing the paths that may only shrink, read at each repository's base.
    shrink_only_baselines: tuple[str, ...]
    #: Commits of each base branch read for the tickets they cite.
    commit_log_limit: int = Field(ge=1)
    #: With less than this left of the pass, no line is derived.
    derive_min_s: int = Field(ge=1)
    #: Seconds before the pass's end at which a derivation stops, left for storing lines and the alarm.
    store_reserve_s: int = Field(ge=0)
    #: How far back the ledger's ended jobs are read (OMN-28285).
    history_lookback_s: int = Field(ge=1)
    #: TERMINAL rows of one lane no further apart than this are one job's.
    history_one_job_s: int = Field(ge=0)
    #: The most seconds of a pass the whole history read may take.
    history_read_max_s: int = Field(ge=1)


class ModelSiteCommit(BaseModel):
    """One commit of a base branch: its subject and the files it changed."""

    model_config = _FROZEN

    subject: str
    paths: tuple[str, ...]


class ModelSiteRepo(BaseModel):
    """One repository as read at its base branch."""

    model_config = _FROZEN

    repo: str = Field(min_length=1)
    base: str = Field(min_length=1)
    tree: frozenset[str]
    baseline: frozenset[str] = frozenset()
    #: Newest first; only those whose subject cites a ticket.
    commits: tuple[ModelSiteCommit, ...] = ()


class ModelFloorBackfillRequest(BaseModel):
    """One pass's reading at its end."""

    model_config = _FROZEN

    #: Lanes running plus lanes this pass placed.
    count: int = Field(ge=0)
    #: The count the pass fills to: the floor, or the settings' ceiling when that is lower.
    floor: int = Field(ge=0)
    #: Lines still queued and unplaced when the pass ended.
    pending: int = Field(ge=0)
    #: Slots of the pass's room the queue did not fill.
    unfilled: int = Field(default=0, ge=0)
    #: Tickets a CLAIM with no TERMINAL after it names.
    claimed_tickets: tuple[str, ...] = ()
    #: The refusal that ended the pass after it read the count; such a pass derives nothing.
    refusal: str = ""
    #: The newest CLAIM of each remote lane, and those whose lane still runs, for the host alarm (OMN-28116 AC15).
    remote_claims: tuple[ModelOpenClaim, ...] = ()
    running_claims: tuple[ModelOpenClaim, ...] = ()
    #: The umbrella ticket set the pass read, which the floor step's own process uses (OMN-28116).
    umbrella_tickets: tuple[str, ...] | None = None


class ModelFloorSnapshot(BaseModel):
    """The hourly Linear snapshot as read."""

    model_config = _FROZEN

    operator: str = Field(min_length=1)
    #: When the file was written, the ``Read at:`` time of the lines made from it.
    read_at: str
    issues: tuple[dict[str, Any], ...]


class ModelFloorKeptOff(BaseModel):
    """Tickets the settings store holds back from the floor step's derivation."""

    model_config = _FROZEN

    tickets: dict[str, str] = Field(default_factory=dict)

    @field_validator("tickets")
    @classmethod
    def _validate_tickets(cls, v: dict[str, str]) -> dict[str, str]:
        for key, reason in v.items():
            if not re.fullmatch(r"OMN-\d+", key):
                raise ValueError(f"invalid ticket key: {key}")
            if not reason.strip():
                raise ValueError(f"empty reason for ticket {key}")
        return v


class ModelFloorPlanRequest(BaseModel):
    """Everything the decision reads; the runtime has done the reading."""

    model_config = _FROZEN

    reading: ModelFloorBackfillRequest
    alarm_after_passes: int = Field(ge=1)
    #: Passes in a row under the floor before this one.
    passes_before: int = Field(default=0, ge=0)
    #: Whether this run of passes already delivered its alarm.
    alarm_delivered: bool = False
    #: None when no line is to be derived, or the snapshot is unread.
    snapshot: ModelFloorSnapshot | None = None
    #: Tickets any line of the lane queue names.
    queued_tickets: tuple[str, ...] = ()
    unread: tuple[str, ...] = ()
    #: The repositories a site is derived in; empty when no line is to be derived.
    repos: tuple[ModelSiteRepo, ...] = ()
    #: Each ticket's ended jobs, handed to the backfill with its fact (OMN-28285).
    ended_jobs: Mapping[str, tuple[ModelEndedJob, ...]] = Field(default_factory=dict)
    #: Asked before each ticket, and True ends the reading; None reads them all.
    out_of_time: Callable[[], bool] | None = None
    #: Given by a test; else the settings store's record is read.
    kept_off: ModelFloorKeptOff | None = None


class ModelFloorPlan(BaseModel):
    """What the pass does at its end."""

    model_config = _FROZEN

    #: Passes in a row, this one included, that ended under the floor; 0 at or over it.
    passes_under: int = Field(ge=0)
    #: What the queue backfill compute derives lines from, best ticket first; None when no line is to be derived.
    facts: ModelQueueBackfillRequest | None = None
    #: Open tickets of the snapshot that gave no line, counted by reason.
    skipped: dict[str, int] = Field(default_factory=dict)
    #: Open tickets not read because ``derive_until`` came first.
    tickets_unread: int = Field(default=0, ge=0)
    #: The alarm's text when it is to be raised now, else empty.
    alarm_detail: str = ""


class ModelFloorBackfillResult(BaseModel):
    """What the floor step did."""

    model_config = _FROZEN

    count: int = Field(ge=0)
    floor: int = Field(ge=0)
    passes_under: int = Field(ge=0)
    #: Lane names of the lines stored in the lane queue.
    stored: tuple[str, ...] = ()
    skipped: dict[str, int] = Field(default_factory=dict)
    #: ``<source>: <reason>`` for each source the pass could not read.
    unread: tuple[str, ...] = ()
    alarm: Literal["", "delivered", "undelivered"] = ""
    alarm_failure: str = ""
    #: How the pass's deadline cut the derivation short; empty when it did not.
    deadline: str = ""
    #: ``<host>: <text>`` for each host alarm this pass raised or ended.
    host_alarms: tuple[str, ...] = ()
    #: One ``ticket=<id> reason=<reason>`` for each line the backfill left out by name (OMN-28285).
    skipped_lines: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        """The lines the pass prints after its FILL line."""
        out: list[str] = []
        if self.stored:
            out.append(
                f"BACKFILL stored={len(self.stored)} lanes={','.join(self.stored)}"
            )
        if self.skipped:
            counted = " ".join(f"{k}={v}" for k, v in sorted(self.skipped.items()))
            out.append(f"BACKFILL-SKIPPED {counted}")
        out.extend(f"BACKFILL-SKIP {each}" for each in self.skipped_lines)
        if self.deadline:
            out.append(f"BACKFILL-DEADLINE {self.deadline}")
        out.extend(f"UNREAD {source}" for source in self.unread)
        if self.alarm == "delivered":
            out.append(
                f"ALARM delivered count={self.count} floor={self.floor} passes={self.passes_under}"
            )
        elif self.alarm == "undelivered":
            out.append(f"ALARM-UNDELIVERED {self.alarm_failure}")
        out.extend(f"HOST-IDLE {each}" for each in self.host_alarms)
        return out
