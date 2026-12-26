# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's host-down condition (OMN-28167)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumHostDownAlarmOutcome(StrEnum):
    """OK: every host answered or is still inside the bound. ALARM: one is down, or the observer can read none. INDETERMINATE: none is down and a probe could not run."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelHostDownAlarmCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False probes without keeping the failure times or delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelHostDownAlarmResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumHostDownAlarmOutcome
    alarms: tuple[str, ...]
    #: The alarming subjects, the hosts still inside the bound and the probes that could not run.
    reasons: tuple[str, ...]
    evidence: str
    #: The hosts whose probe answered; their open episodes end.
    answered: tuple[str, ...] = ()
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumHostDownAlarmOutcome",
    "ModelHostDownAlarmCommand",
    "ModelHostDownAlarmResult",
]
