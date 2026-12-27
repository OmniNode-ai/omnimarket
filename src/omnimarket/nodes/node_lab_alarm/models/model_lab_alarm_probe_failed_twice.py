# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's probe-failed-twice condition (OMN-28605)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EnumProbeFailedTwiceOutcome(StrEnum):
    """OK: no watched probe has failed in a row. ALARM: one has. INDETERMINATE: the verdicts could not answer."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelProbeFailedTwiceRules(BaseModel):
    """The condition's contract block: which probes are watched and how many failures in a row alarm."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_ids: tuple[str, ...] = Field(min_length=1)
    consecutive_failures: int = Field(ge=2)
    timeout_seconds: float = Field(gt=0)


class ModelProbeVerdictRow(BaseModel):
    """The columns of one board probe result row the condition reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    check_id: str
    outcome: Literal["PASS", "FAIL", "INDETERMINATE"]
    reasons: tuple[str, ...] = ()
    evidence_items: tuple[str, ...] = ()
    finished_at: AwareDatetime


class ModelProbeVerdictPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelProbeVerdictRow, ...]
    #: Older rows exist than the page holds.
    truncated: bool


class ModelProbeFailedTwiceCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False delivers nothing (the probe form).
    write: bool = True


class ModelProbeFailedTwiceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumProbeFailedTwiceOutcome
    alarms: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    delivery: tuple[str, ...] = ()
    failure: str = ""
