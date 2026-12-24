# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, readings, verdict and settings of the read-first command."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumReadFirstVerdict(StrEnum):
    """What the job does next."""

    NOTHING_CHANGED = "NOTHING-CHANGED"
    PROCEED = "PROCEED"


class ModelReadFirstRequest(BaseModel):
    """The command line: which criteria of which ticket to read on which worktree."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str = Field(min_length=1)
    labels: tuple[str, ...] = Field(min_length=1)
    criteria_file: str = Field(min_length=1)
    worktree: str = Field(min_length=1)


class ModelReadFirstReading(BaseModel):
    """One falsifier command as it ran."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    command: str
    exit_code: int
    output_tail: str


class ModelReadFirstResult(BaseModel):
    """The verdict, its reason and every command that ran."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumReadFirstVerdict
    ticket: str
    head: str = ""
    reason: str = ""
    readings: tuple[ModelReadFirstReading, ...] = ()


class ModelReadFirstSettings(BaseModel):
    """The settings-store document: each field it holds replaces the contract default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    time_limit_seconds: float | None = Field(default=None, gt=0)
    allowed_runners: tuple[tuple[str, ...], ...] | None = None
