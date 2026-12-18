# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed Mac-step row the send gate writes when it refuses a Mac-bound brief (OMN-19998)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")
STEP_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"


class ModelLabFillMacStepRequest(BaseModel):
    """One refused Mac step: its queue id, the lane and ticket it came with, and the brief that named it."""

    model_config = _FROZEN

    step_id: str = Field(pattern=STEP_ID_PATTERN)
    lane: str
    ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    repo: str = ""
    terms: tuple[str, ...] = ()
    brief: str = Field(min_length=1)
    # What a mac-launchd step asks the host to run, from a closed list; empty for every other step.
    command: str = ""
    ledger_id: str = "rolling-work-ledger"
    requested_by_lane: str = "lab-fill"


class ModelLabFillMacStepResult(BaseModel):
    """Whether the row reached the ledger host; a resend of the same step id reads ``duplicate``."""

    model_config = _FROZEN

    outcome: Literal["appended", "duplicate", "refused", "error", "no-appender"]
    row: str = ""
    message: str = ""
