# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the drift-to-lane-queue step (OMN-24239): its overlay, request and result."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_drift_open_item import ModelDriftState


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelDriftQueueTarget(_Frozen):
    """The cells of the lane queue line a drift item becomes."""

    ticket: str = Field(pattern=r"^OMN-\d+$")
    repo: str = Field(min_length=1)
    #: The queue line's host cell, which the runner reads as the host to place on.
    host: str = Field(min_length=1)
    model: str = Field(min_length=1)
    lease_ttl_seconds: int = Field(ge=1)


class ModelDriftQueueBounds(_Frozen):
    #: An item open for less than this is not queued.
    open_after_hours: float = Field(ge=0)
    #: One line per cause key inside this window, counted from the last line queued for it.
    window_hours: float = Field(gt=0)
    max_lines_per_pass: int = Field(ge=1)


class ModelDriftQueueOverlay(_Frozen):
    """Deployment values of the step. No key has a default."""

    #: The host drift checker's state file, relative to the registry root.
    state_path: str = Field(min_length=1)
    queue: ModelDriftQueueTarget
    bounds: ModelDriftQueueBounds
    excluded_kinds: tuple[str, ...]
    excluded_keys: tuple[str, ...]


class ModelHostDriftLaneQueueRequest(_Frozen):
    state: ModelDriftState
    #: A dry run stores no line and no window record.
    dry_run: bool


class ModelDriftQueuedLine(_Frozen):
    cause_key: str
    lane: str


class ModelDriftQueueNotQueued(_Frozen):
    cause_key: str
    reason: str


class ModelHostDriftLaneQueueResult(_Frozen):
    host: str
    items_read: int
    dry_run: bool
    #: Lines stored, or that would be stored on a dry run.
    queued: tuple[ModelDriftQueuedLine, ...]
    skipped: tuple[ModelDriftQueueNotQueued, ...]
    #: Lines the queue's own intake would refuse; none is stored.
    refused: tuple[ModelDriftQueueNotQueued, ...]
