# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay the work drive scheduled effect reads. Every value is declared; there is no default."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.ledger_read.model_ledger_read_route import (
    ModelCommandLedgerReadRoute,
    ModelFileLedgerReadRoute,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)


class ModelWorkDriveScheduleOverlay(ModelScheduleDeclaration):
    """The cadence of the pass, the window it reads and the words and repositories it judges by."""

    window_seconds: int = Field(gt=0)
    #: A claim that names no run is live this long after its stamp, then dead; the contract's value where unnamed.
    claim_without_run_seconds: int | None = Field(default=None, gt=0)
    ended_with_draft: frozenset[str] = Field(min_length=1)
    repositories: tuple[str, ...] = Field(min_length=1)
    #: The placing switch. Off unless the record turns it on: a pass with it off stores no queue line.
    placing: bool = False
    #: The most queue lines one pass may store; the queue's own placer keeps the limits of each host.
    max_lines_per_pass: int = Field(default=0, ge=0)
    #: The most jobs of this work drive alive at once, counted from open CLAIM rows, waiting queue lines
    #: and sent jobs still due. A record that names no number lets none be sent.
    max_jobs_alive: int = Field(default=0, ge=0)
    #: The delegation backend the last try of a planner job pins. Empty unless the record names one.
    last_try_backend_id: str = ""
    #: The variable that names the PR watcher's state file, read as the list of open changes where the host holds one.
    watcher_state_env: str | None = None
    #: A watcher state whose last tick is older than this is unread; declared with the variable that names the file.
    watcher_max_age_seconds: int | None = Field(default=None, gt=0)
    #: The accounts whose changes are planned. A record that names none plans nothing.
    planned_authors: frozenset[str] = frozenset()
    #: Repositories and changes (name#number) that are never planned.
    left_out_repositories: frozenset[str] = frozenset()
    left_out_changes: frozenset[str] = frozenset()
    #: Heads already decided as accepted, each name#number@head; a moved head is listed with both.
    accepted_heads: tuple[str, ...] = ()
    ledger_read: Annotated[
        ModelFileLedgerReadRoute | ModelCommandLedgerReadRoute,
        Field(discriminator="route"),
    ]

    @model_validator(mode="after")
    def _a_named_watcher_has_an_age(self) -> ModelWorkDriveScheduleOverlay:
        if self.watcher_state_env and self.watcher_max_age_seconds is None:
            raise ValueError("watcher_state_env needs watcher_max_age_seconds")
        return self


class ModelWorkDriveHandPass(BaseModel):
    """The contract's declared values of a pass run by hand."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tick_interval_ms: int = Field(gt=0)
