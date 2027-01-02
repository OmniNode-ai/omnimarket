# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The event of one work drive pass: the changes and the next step of each, shared by the nodes that make and act on it."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

#: How the lane of a job this work drive places begins: a second reader's and a writer's.
READER_LANE_PREFIX = "reading2-"
WRITER_LANE_PREFIX = "writer2-"


class ModelWorkDriveStep(BaseModel):
    """One listed change and its next step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    number: int
    head: str | None
    reason: str
    owner: str
    due: bool
    obligation_id: str | None
    since: str | None
    writer: str | None
    #: The ticket the change's title names, or None when it names none.
    ticket: str | None = None
    red_contexts: tuple[str, ...] = ()
    #: How many readings of the window refused a head of this change.
    refusals: int = 0
    #: Whether a row of the window names the change; a change nobody worked in the window is listed and never placed.
    named_in_rows: bool = True
    #: The head the record names as accepted, or None; it may differ from the head.
    accepted_head: str | None = None
    blocker: str | None = None


class ModelWorkDriveSteps(BaseModel):
    """The list one pass made; counts cover every answer, also those not listed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    made_at: datetime
    window_start: datetime
    counts: dict[str, int]
    changes: tuple[ModelWorkDriveStep, ...]
    blocked: tuple[ModelWorkDriveStep, ...] = ()
    #: The placing switch of the settings record, as this pass read it.
    placing: bool = False
    #: The most queue lines one pass may store, as this pass read it.
    max_lines_per_pass: int = Field(default=0, ge=0)
    #: The most jobs of this work drive alive at once; None names no limit.
    max_jobs_alive: int | None = Field(default=None, ge=0)
    #: The lanes of this work drive whose CLAIM row is open and whose run is not seen dead.
    live_job_lanes: tuple[str, ...] = ()
    #: The delegation backend a job's last try pins, as the settings record names it; empty refuses the last try.
    last_try_backend_id: str = ""
