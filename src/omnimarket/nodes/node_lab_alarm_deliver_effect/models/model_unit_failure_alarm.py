# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``config.unit_failure_alarm``: how a unit's end is named (OMN-28112)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelUnitFindingExit(BaseModel):
    """One exit status by which a unit reports a finding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str = Field(min_length=1)
    status: int = Field(ge=1)


class ModelUnitFailureAlarmConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    failed_condition: str = Field(min_length=1)
    finding_condition: str = Field(min_length=1)
    finding_exits: tuple[ModelUnitFindingExit, ...]


__all__ = ["ModelUnitFailureAlarmConfig", "ModelUnitFindingExit"]
