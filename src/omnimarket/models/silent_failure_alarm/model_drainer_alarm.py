# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the hook-emit drainer's host says about it in, the drainer verdict out."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelDrainerObservation(BaseModel):
    """One read of the drainer: its supervisor job, its interpreter and its own status file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The supervisor's answer: the job is running, is not (unloaded, exited, failing to spawn), or
    # the supervisor could not be asked.
    job_state: Literal["running", "not-running", "unknown"]
    job_detail: str = ""
    # The interpreter the installed job names; None when no installed job could be read.
    interpreter_path: str | None = None
    interpreter_present: bool | None = None
    # False when the drainer status file is absent or unusable: the drainer is telling us nothing.
    status_readable: bool = True
    last_cycle_at: AwareDatetime | None = None
    last_publish_at: AwareDatetime | None = None
    journal_depth: int = Field(default=0, ge=0)
    # The commit the installed unit records when it runs a revision rather than the clone.
    revision: str | None = None
    # A ``--revision`` run of the installer is under way on this host.
    install_in_progress: bool = False

    def revision_hold(self) -> str | None:
        """Why a reinstall from the clone must not replace this drainer; None when it may."""
        if self.install_in_progress:
            return "a revision install is in progress"
        if (
            self.revision is not None
            and self.job_state == "running"
            and self.interpreter_present is not False
        ):
            return f"the job runs recorded revision {self.revision}"
        return None


class ModelDrainerRepair(BaseModel):
    """The reinstall the tick ran, and the read it took after it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    succeeded: bool
    detail: str = ""
    after: ModelDrainerObservation
    # True when no installer ran because a recorded revision or its install was found.
    held: bool = False


class ModelDrainerRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    host: str
    before: ModelDrainerObservation
    # None when no repair was attempted this tick.
    repair: ModelDrainerRepair | None = None
    stale_minutes: int = Field(default=15, gt=0)


class ModelDrainerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    alarm: bool
    state: Literal["LIVE", "DEAD", "UNKNOWN"]
    # job-not-running, interpreter-missing, status-absent, publish-stale: the first read's findings.
    reasons: tuple[str, ...] = ()
    # True when reinstalling the drainer is the right move for these reasons.
    repair_safe: bool = False
    # healed: the read after the reinstall is clean; failed: still bad; skipped: not attempted.
    repair_outcome: Literal["none", "healed", "failed", "skipped"] = "none"
    fix: str = ""
    friction_cells: str = ""
    alert_text: str = ""
