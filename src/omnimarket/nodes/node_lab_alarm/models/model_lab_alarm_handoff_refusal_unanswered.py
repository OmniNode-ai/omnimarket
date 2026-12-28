# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's handoff-refusal-unanswered condition (OMN-23242)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumHandoffRefusalOutcome(StrEnum):
    """OK: no refusal notice is unanswered past the bound. ALARM: one is. INDETERMINATE: the rows or a PR list were unread."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelHandoffRefusalCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelHandoffRefusalResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumHandoffRefusalOutcome
    alarms: tuple[str, ...]
    #: Pull requests with a notice that are answered, inside the bound or closed: their episodes end.
    cleared_subjects: tuple[str, ...]
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumHandoffRefusalOutcome",
    "ModelHandoffRefusalCommand",
    "ModelHandoffRefusalResult",
]
