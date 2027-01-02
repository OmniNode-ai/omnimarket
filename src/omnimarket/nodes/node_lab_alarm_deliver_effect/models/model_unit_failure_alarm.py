# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``config.unit_failure_alarm``: how a unit's end is named (OMN-28112)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_drift_open_item import ModelDriftOpenItem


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
    open_items_path: str = Field(min_length=1)
    error_line_pattern: str = Field(min_length=1)
    log_tail_bytes: int = Field(ge=1)
    error_line_limit: int = Field(ge=1)
    #: How long one read of the unit file or the journal may take.
    read_timeout_seconds: float = Field(gt=0)


class ModelUnitEnd(BaseModel):
    """One ended unit run and what the host read of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config: ModelUnitFailureAlarmConfig
    host: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    succeeded: bool
    #: The exit is one the contract declares as the unit reporting what it found.
    finding: bool
    exit_status: str
    #: What the run wrote; empty when nothing could be read.
    log_text: str
    #: True when ``log_text`` holds only this run's lines; false when it is the tail of a log with no run boundary.
    bounded: bool
    open_items: tuple[ModelDriftOpenItem, ...]
    now: str


class ModelUnitLog(BaseModel):
    """The lines the host read for one run, and the log's size at its end (None when there is no log file)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    bounded: bool
    size: int | None


class ModelUnitFailureReading(BaseModel):
    """The run's error line with credentials masked, its cause, and the host's open items after it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    error_line: str
    #: Empty unless the run failed.
    cause: str
    open_items: tuple[ModelDriftOpenItem, ...]


__all__ = [
    "ModelUnitEnd",
    "ModelUnitFailureAlarmConfig",
    "ModelUnitFailureReading",
    "ModelUnitFindingExit",
    "ModelUnitLog",
]
