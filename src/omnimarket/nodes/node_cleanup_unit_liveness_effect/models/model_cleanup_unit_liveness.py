# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the cleanup unit liveness check (OMN-26097)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCleanupUnitLivenessRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    user: bool = False  # read the systemd user manager instead of the system manager
    history_file: str = (
        ""  # the run history of the caller's own state file; "" keeps none
    )
    record_history: bool = (
        False  # write the history back; the only write the check makes
    )


class ModelDeadCleanupUnit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    reasons: tuple[str, ...] = Field(min_length=1)


class ModelCleanupUnitLivenessResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dead: tuple[ModelDeadCleanupUnit, ...] = ()
    status_line: str  # names every dead unit, or says none is dead
    alarm_lines: tuple[str, ...] = ()  # one per dead unit, for the disk alarm
