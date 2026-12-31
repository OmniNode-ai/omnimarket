# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts about one worktree folder, and whether the lane it names still runs (OMN-28798)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumWorktreeLaneState(StrEnum):
    RUNNING = "running"
    UNKNOWN = "unknown"
    ENDED = "ended"
    NOT_A_LANE = "not_a_lane"


class ModelWorktreeLaneRunningRequest(BaseModel):
    """What one host read about the lane a worktree folder may name. ``None`` is "not read"."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    folder: str = Field(
        min_length=1, description="First folder under the worktree root"
    )
    claim_rows: tuple[str, ...] = Field(description="CLAIM and TERMINAL ledger rows")
    claim_rows_age_seconds: int | None = Field(description="Age of the ledger read")
    claim_rows_max_age_seconds: int = Field(gt=0)
    claim_read_refusal: str = Field(
        default="", description="Why the read is not trusted"
    )
    lane_has_process: bool | None = Field(
        description="A process works in the tree or the lane's run folder on this host"
    )
    unfinished_receipt_lanes: tuple[str, ...] | None = Field(
        description="Lanes with a run on this host that has written no end receipt"
    )


class ModelWorktreeLaneRunningResult(BaseModel):
    """``keep`` is true for every state in which the tree must not be removed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    folder: str
    state: EnumWorktreeLaneState
    keep: bool
    reason: str
