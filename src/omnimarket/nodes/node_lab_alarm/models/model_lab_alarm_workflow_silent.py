# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's workflow-silent condition (OMN-21895)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumWorkflowSilentOutcome(StrEnum):
    """OK: every watched workflow succeeded inside its bound. ALARM: one did not. INDETERMINATE: a list was unreadable."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelWorkflowSilentCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without keeping a streak or delivering, so a probe changes nothing.
    write: bool = True


class ModelWorkflowSilentResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumWorkflowSilentOutcome
    readings: tuple[str, ...]
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which subjects are still waiting on their streak.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumWorkflowSilentOutcome",
    "ModelWorkflowSilentCommand",
    "ModelWorkflowSilentResult",
]
