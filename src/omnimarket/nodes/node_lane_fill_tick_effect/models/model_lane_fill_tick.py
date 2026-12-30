# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane fill tick's request, refusal and result (OMN-28003)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillResult,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "EnumLaneFillRefusal",
    "ModelLaneFillRefusal",
    "ModelLaneFillTickRequest",
    "ModelLaneFillTickResult",
    "ModelPassBudget",
    "ModelPassReached",
    "ModelPreviousPass",
    "ModelQueueLow",
]


class EnumLaneFillRefusal(StrEnum):
    """Why a pass sent nothing. Each value is one cause with one exit code (see the runtime)."""

    #: floor above ceiling: the arguments are wrong (exit 78).
    BAD_BOUNDS = "bad-bounds"
    #: a directory the pass needs is absent (exit 78).
    DIRECTORY_MISSING = "directory-missing"
    #: the queue's store holds no placement settings row (exit 69).
    SETTINGS_ABSENT = "settings-absent"
    #: the lanes running could not be read from the ledger, so the room is unknown (exit 69).
    LANES_UNREADABLE = "lanes-unreadable"
    #: the settings' runner is not on this host, so no line could be placed (exit 69).
    RUNNER_ABSENT = "runner-absent"
    #: the queue's store or the secret store could not be read (exit 69).
    STORE_UNAVAILABLE = "store-unavailable"
    #: the queue refused the pass's own lines (exit 65).
    LINE_REFUSED = "line-refused"


class ModelLaneFillRefusal(BaseModel):
    model_config = _FROZEN

    kind: EnumLaneFillRefusal
    detail: str = Field(min_length=1)


class ModelPassBudget(BaseModel):
    """The contract's ``pass_budget``: the CronJob's deadline and what one placement and the pod's end cost inside it."""

    model_config = _FROZEN

    deadline_s: int = Field(ge=1)
    #: The longest one placement was measured to take with a full wave of them running.
    placement_s: int = Field(ge=1)
    margin_s: int = Field(ge=0)
    #: Kept back from the floor step for the FILL line, the alarms and the waiting report that follow it.
    closing_s: int = Field(ge=0)
    #: Lines leased for each lane of room, since a refused line places nothing.
    lease_factor: int = Field(ge=1)

    @model_validator(mode="after")
    def _a_placement_fits(self) -> ModelPassBudget:
        if self.placement_s + self.margin_s >= self.deadline_s:
            raise ValueError("no placement fits inside the pass's deadline")
        return self

    @property
    def last_start_s(self) -> int:
        """The latest a placement may start, in seconds after the job's start."""
        return self.deadline_s - self.placement_s - self.margin_s


class ModelPassReached(BaseModel):
    """How far one pass got, written as each of its steps ends: a pass killed at its deadline leaves no log."""

    model_config = _FROZEN

    started_at: datetime
    #: The last step that ended.
    stage: str = "pass-start"
    #: The seconds of each step that ended, in the order they ran.
    seconds: dict[str, float] = Field(default_factory=dict)
    #: False until the pass returns, so a kept False is a pass that never did.
    ended: bool = False


class ModelPreviousPass(BaseModel):
    """What the queue's store keeps between passes: the last pass that could place, and how far the newest one got."""

    model_config = _FROZEN

    #: When the last pass that could place read the lane rows; a lane that ended later ended since it. None until one has.
    read_at: datetime | None = None
    #: The lanes whose missing TERMINAL that pass wrote: it counted them, so their rows do not count again.
    settled: tuple[str, ...] = ()
    #: The newest pass, which may be a later one than ``read_at``'s.
    reached: ModelPassReached | None = None


class ModelQueueLow(BaseModel):
    """The stored lines cover less than the warning time of placements (OMN-28003 AC15)."""

    model_config = _FROZEN

    #: The lines still waiting in the queue's store when the pass ended.
    stored: int = Field(ge=0)
    #: The lanes placed in the last ``seconds``, this pass's own included.
    placements: int = Field(ge=1)
    #: The stored warning time, cut to the span of lane rows the pass reads.
    seconds: int = Field(ge=1)


class EnumLaneBoundSource(StrEnum):
    """Where a floor or ceiling in force came from."""

    STORE = "store"
    COMMAND_LINE = "command-line"


class ModelLaneFillTickRequest(BaseModel):
    """One pass: the floor and ceiling on running lanes and how long the pass may run."""

    model_config = _FROZEN

    min_lanes: int = Field(ge=0)
    max_lanes: int = Field(ge=0)
    #: The seconds the pass has to place (the CronJob's deadline); no placement starts too late to end inside it.
    run_seconds: int = Field(ge=1)
    #: Read the settings, the running lanes and this host's runner and secrets, then stop: nothing is leased or placed.
    dry_run: bool = False

    @model_validator(mode="after")
    def _floor_under_ceiling(self) -> ModelLaneFillTickRequest:
        if self.min_lanes > self.max_lanes:
            raise ValueError(
                f"the floor {self.min_lanes} is above the ceiling {self.max_lanes}"
            )
        return self


class ModelLaneFillTickResult(BaseModel):
    """What the pass read and did. ``refusal`` is set when it ended with nothing leased."""

    model_config = _FROZEN

    min_lanes: int = Field(ge=0)
    floor_source: EnumLaneBoundSource = EnumLaneBoundSource.COMMAND_LINE
    ceiling_source: EnumLaneBoundSource = EnumLaneBoundSource.COMMAND_LINE
    #: The ceiling in force: the smaller of the store's (else the request's) and the settings' ``max_running_lanes``.
    #: None on a refusal made before the settings were read, which has no ceiling in force.
    ceiling: int | None = Field(ge=0)
    running: int = Field(ge=0)
    #: The running lanes the floor does not count (the contract's ``floor_count``); the ceiling counts them too.
    not_workers: int = Field(default=0, ge=0)
    room: int = Field(ge=0)
    #: The lanes that ended since the previous pass; the room is the floor less the running count, plus these.
    ended: int = Field(default=0, ge=0)
    leased: int = Field(ge=0)
    placed: int = Field(ge=0)
    pending: int = Field(ge=0)
    placed_lanes: tuple[str, ...] = ()
    #: Under the floor with nothing pending: the session must add work.
    queue_empty: bool = False
    #: Set while the stored lines cover less than the warning time of placements.
    queue_low: ModelQueueLow | None = None
    shortfall: str = ""
    #: The live lane processes the lab hosts reported; ``running`` adds the lanes still starting and those of an unread host.
    live: int = Field(default=0, ge=0)
    unread_hosts: tuple[str, ...] = ()
    #: ``lane:outcome`` of each lane this pass wrote the missing TERMINAL of.
    settled_lanes: tuple[str, ...] = ()
    refusal: ModelLaneFillRefusal | None = None
    #: The pass asked for a dry run: it leased nothing. Unless it was refused, ``room`` is what a real pass would take.
    dry_run: bool = False
    #: Each P0 line the pass left unplaced, as ``lane: refusal``.
    p0_unplaced: tuple[str, ...] = ()
    #: What the floor step did; None on a pass that did not run it.
    floor: ModelFloorBackfillResult | None = None
    #: The lines this pass named to the parent lane in its one MSG, and why that MSG could not be sent.
    waiting_report: tuple[str, ...] = ()
    waiting_report_failed: str = ""

    @model_validator(mode="after")
    def _ceiling_on_a_pass_that_ran(self) -> ModelLaneFillTickResult:
        if self.ceiling is None and self.refusal is None:
            raise ValueError("ceiling is absent on a pass that was not refused")
        return self

    @classmethod
    def refused_pass(
        cls,
        kind: EnumLaneFillRefusal,
        detail: str,
        *,
        dry_run: bool,
        min_lanes: int,
        ceiling: int | None,
        running: int = 0,
        floor_source: EnumLaneBoundSource = EnumLaneBoundSource.COMMAND_LINE,
        ceiling_source: EnumLaneBoundSource = EnumLaneBoundSource.COMMAND_LINE,
        p0_unplaced: tuple[str, ...] = (),
    ) -> ModelLaneFillTickResult:
        """The one result of a refused pass: nothing leased, and whether the pass asked was a dry run."""
        return cls(
            min_lanes=min_lanes,
            floor_source=floor_source,
            ceiling_source=ceiling_source,
            ceiling=ceiling,
            running=running,
            room=0,
            leased=0,
            placed=0,
            pending=0,
            refusal=ModelLaneFillRefusal(kind=kind, detail=detail),
            p0_unplaced=p0_unplaced,
            dry_run=dry_run,
        )

    def tick_line(self) -> str:
        """The one line the pass prints; a refusal reads ``REFUSED <kind>: <detail>`` first."""
        left = "".join(f"\nP0-UNPLACED {line}" for line in self.p0_unplaced)
        floor = (
            "".join(f"\n{each}" for each in self.floor.lines()) if self.floor else ""
        )
        report = (
            f"\nWAITING-REPORT {','.join(self.waiting_report)}"
            if self.waiting_report
            else ""
        )
        if self.waiting_report_failed:
            report += f"\nWAITING-REPORT-FAILED {self.waiting_report_failed}"
        if self.refusal is not None:
            return f"FILL REFUSED {self.refusal.kind.value}: {self.refusal.detail}{floor}{left}{report}"
        label = "FILL DRY-RUN" if self.dry_run else "FILL"
        line = (
            f"{label} running={self.running} floor={self.min_lanes} ceiling={self.ceiling} "
            f"room={self.room} leased={self.leased} placed={self.placed} pending={self.pending}"
        )
        line += f" live={self.live}"
        if self.not_workers:
            line += f" not-workers={self.not_workers}"
        if self.ended:
            line += f" ended={self.ended}"
        if self.placed_lanes:
            line += " lanes=" + ",".join(self.placed_lanes)
        if self.unread_hosts:
            line += " unread=" + ",".join(self.unread_hosts)
        line += f" floor-source={self.floor_source.value} ceiling-source={self.ceiling_source.value}"
        if self.settled_lanes:
            line += "\nSETTLED " + ",".join(self.settled_lanes)
        if self.queue_empty:
            line += "\nQUEUE-EMPTY under the floor with nothing queued to send"
        if self.queue_low is not None:
            line += (
                f"\nQUEUE-LOW stored={self.queue_low.stored} "
                f"placements={self.queue_low.placements} seconds={self.queue_low.seconds}"
            )
        if self.shortfall:
            line += f"\nSHORTFALL {self.shortfall}"
        return line + floor + left + report
