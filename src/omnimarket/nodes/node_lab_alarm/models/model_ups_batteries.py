# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract, command and reading for the lab UPS condition."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.lab_alarm_delivery import ModelLabAlarmDeliveryRequest


class ModelUpsBatteriesRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    minimum_units: int = Field(gt=0)
    status_command: tuple[str, ...] = Field(min_length=1)


class ModelUpsBatteriesCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    write: bool


class ModelUpsBatteriesResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reading: ModelLabAlarmDeliveryRequest
    delivery: tuple[str, ...] = ()
    failure: str = ""
