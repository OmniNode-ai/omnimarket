# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the Mac-step surface node (OMN-27737)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# The closed list of reasons a step is Mac-only or orchestrator-only.
MAC_STEP_REASONS: tuple[str, ...] = (
    "mac-login",
    "mac-launchd",
    "mac-only-data",
    "operator-decision",
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ModelMacStepSurfaceRequest(BaseModel):
    """One operation: record a typed step, or surface the open steps in the given ledger rows."""

    model_config = _FROZEN

    operation: Literal["record_step", "surface_open"]
    # record_step: the step a finder found. A missing or unlisted reason is refused by the handler.
    step_id: str = ""
    reason: str = ""
    ticket: str = Field(default="", pattern=r"^(OMN-[0-9]+)?$")
    lane: str = ""
    repo: str = ""
    brief: str = ""
    # surface_open: the recorded ledger rows and the current time (UTC, ledger time format).
    ledger_lines: tuple[str, ...] = ()
    now: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)?$")
    limit: int = Field(default=10, ge=1)
    orchestrator_lane: str = "orchestrator-31d9-swarm"
    surfacing_lane: str = "mac-step-surface"
    ledger_id: str = "rolling-work-ledger"
    timeout_s: float = Field(default=30.0, gt=0)


class ModelMacStepSurfaceResult(BaseModel):
    """What the operation did; rows are the ledger rows it sent."""

    model_config = _FROZEN

    outcome: Literal[
        "appended", "duplicate", "refused", "error", "surfaced", "none-open"
    ]
    surfaced_step_ids: tuple[str, ...] = ()
    rows: tuple[str, ...] = ()
    message: str = ""
