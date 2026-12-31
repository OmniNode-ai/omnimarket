# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's dlq-depth condition (OMN-24939)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumDlqDepthOutcome(StrEnum):
    """OK: every dead-letter topic was read and held. ALARM: one took more than its bound. INDETERMINATE: not all read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelDlqDepthCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelDlqDepthResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumDlqDepthOutcome
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which topics breached on an ALARM.
    reasons: tuple[str, ...]
    evidence: str
    topics_read: int = 0
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = ["EnumDlqDepthOutcome", "ModelDlqDepthCommand", "ModelDlqDepthResult"]
