# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's hygiene-last-run-stale condition."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumHygieneLastRunStaleOutcome(StrEnum):
    """OK: all hosts have fresh evidence. ALARM: a host's evidence is stale. INDETERMINATE: a host is unreachable or output is invalid."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelHygieneLastRunStaleCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without keeping a streak or delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelHygieneLastRunStaleResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumHygieneLastRunStaleOutcome
    readings: tuple[str, ...]
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which subjects are still waiting on their streak.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumHygieneLastRunStaleOutcome",
    "ModelHygieneLastRunStaleCommand",
    "ModelHygieneLastRunStaleResult",
]
