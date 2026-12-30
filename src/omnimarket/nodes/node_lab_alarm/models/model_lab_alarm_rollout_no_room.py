# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's rollout-no-room condition (OMN-28116)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumRolloutNoRoomOutcome(StrEnum):
    """OK: no rollout waits past the bound. ALARM: one does. INDETERMINATE: the pods could not be read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelRolloutNoRoomCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelRolloutNoRoomResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumRolloutNoRoomOutcome
    #: One ``namespace/deployment: detail`` line per rollout past the bound.
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which rollouts alarm.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumRolloutNoRoomOutcome",
    "ModelRolloutNoRoomCommand",
    "ModelRolloutNoRoomResult",
]
