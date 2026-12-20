# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the open Mac-step judge (OMN-19998).

The caller has already read the ledger rows and the clock; it hands them over as facts. The
judge reads no file, no clock and no bus.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__: list[str] = ["ModelMacStep", "ModelMacStepRequest", "ModelMacStepResult"]

DEFAULT_LIMIT = 10
DEFAULT_STALE_AFTER_S = 86_400


class ModelMacStepRequest(BaseModel):
    """The ledger rows to read, the current time, the cap and the age past which a step is stale."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_lines: tuple[str, ...] = ()
    # UTC, 'YYYY-MM-DDTHH:MM:SSZ': the same shape as a ledger row's own time cell.
    now: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
    limit: int = Field(default=DEFAULT_LIMIT, ge=1)
    stale_after_s: int = Field(default=DEFAULT_STALE_AFTER_S, ge=1)


class ModelMacStep(BaseModel):
    """One open Mac step with the brief a workflow lane needs to take it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str
    ticket: str
    repo: str
    terms: tuple[str, ...]
    brief_sha: str
    text: str
    written_at: str
    age_s: int
    stale: bool
    lane_brief: str
    # The command a mac-launchd step asks for; empty on a row written before the field existed.
    command: str = ""


class ModelMacStepResult(BaseModel):
    """The open steps, oldest first, capped; ``open_count`` counts them before the cap."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    open_steps: tuple[ModelMacStep, ...] = ()
    open_count: int = 0
    capped: bool = False
