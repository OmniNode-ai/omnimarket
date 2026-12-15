# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed rows and resolutions for the host-unreadable exception class (OMN-27076)."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumUnreadableCause(StrEnum):
    """The cause a throughput tick recorded for an UNREADABLE pool read."""

    NO_ROUTE = "no_route"
    PROBE_UNREAD = "probe_unread"
    UNREAD = "unread"
    UNCLASSIFIED = "unclassified"


class EnumUnreadableAction(StrEnum):
    """What the actor does with one row."""

    RECORD_PATH = "record_path"
    RETRY_READ = "retry_read"
    RETRY_OTHER_PATHS = "retry_other_paths"
    MARK_OUT_OF_PLACEMENT = "mark_out_of_placement"
    QUEUE_FOR_OPERATOR = "queue_for_operator"


class ModelHostUnreadableRow(BaseModel):
    """One exception-queue row of class host-unreadable, as recorded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    key: str
    evidence: str
    proposed_fix: str = ""


class ModelHostUnreadableRequest(BaseModel):
    """Rows to resolve; ``max_retries`` bounds the retries, ``retries_done`` is per row id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelHostUnreadableRow, ...]
    max_retries: int = Field(ge=0)
    retries_done: dict[str, int] = Field(default_factory=dict)


class ModelHostUnreadableDetection(BaseModel):
    """The detector's reading of one row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    key: str
    cause: EnumUnreadableCause
    target: str | None = None
    answered_path: str | None = None
    declared_paths: tuple[str, ...] = ()
    owner: str | None = None
    answered_none: bool = False


class ModelHostUnreadableResolution(BaseModel):
    """The actor's decision for one row; a memory-pressure reading is never one of its outputs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    detection: ModelHostUnreadableDetection
    action: EnumUnreadableAction
    resolved_in_code: bool
    proposal: str
    reason: str


class ModelHostUnreadableOutcome(BaseModel):
    """Every row's resolution, in input order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    resolutions: tuple[ModelHostUnreadableResolution, ...]
