# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the reader run (OMN-27896): every listed reader command, started with no ledger file."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumReaderState(StrEnum):
    OK = "ok"
    FILE_ERROR = "file-error"
    ATTRIBUTE_ERROR = "attribute-error"
    FAILED_EXIT = "failed-exit"
    TIMED_OUT = "timed-out"
    NOT_STARTED = "not-started"
    NO_ROW = "no-row"
    STALE_ROW = "stale-row"


class ModelReaderProcessOutcome(_Frozen):
    """What one started command did."""

    started: bool
    timed_out: bool = False
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""


class ModelReaderCommandResult(_Frozen):
    repository: str
    name: str
    state: EnumReaderState
    exit_code: int | None = None
    rows: int = Field(default=0, ge=0)
    newest_row: str | None = None
    detail: str = ""


class ModelReaderRunRequest(_Frozen):
    correlation_id: str = Field(min_length=1)
    repositories: tuple[str, ...] | None = Field(
        default=None,
        description="Restrict to these registered names; None is every one.",
    )


class ModelReaderRunResult(_Frozen):
    correlation_id: str
    passed: bool
    commands: tuple[ModelReaderCommandResult, ...] = ()
    uncovered: tuple[str, ...] = Field(
        default=(),
        description="Counted runtime openers no listed command covers, 'repository:path'.",
    )
    absent_repositories: tuple[str, ...] = ()
    failure_code: str | None = None
    failure_detail: str = ""
