# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed shapes of the per-machine route: one machine's settings, one forwarder release (OMN-28969)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    ModelHookCloudSendOutcome,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    ModelHookCloudCaptureOverlay,
)
from omnimarket.models.overlay_documents.model_hook_cloud_forward_overlay import (
    ModelHookCloudForwardOverlay,
)


class ModelHookCloudMachineRequest(BaseModel):
    """The whole shared record, the name of the machine reading it and that machine's spool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    settings: ModelHookCloudCaptureOverlay
    machine: str
    spool_dir: Path


class ModelHookCloudMachineSettings(BaseModel):
    """What the machine runs under. ``refused`` is set, and ``settings`` sends nothing, when it is not named."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    settings: ModelHookCloudCaptureOverlay
    refused: ModelHookCloudSendOutcome | None = None


class ModelHookCloudStatusRequest(BaseModel):
    """One drain cycle to record in the status file of a machine's spool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    spool_dir: Path
    filename: str
    settings: ModelHookCloudCaptureOverlay
    settings_source: str
    machine: str
    outcome: ModelHookCloudSendOutcome


class ModelHookCloudStatusWritten(BaseModel):
    """The status file that was written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: Path


class ModelHookCloudReleaseRequest(BaseModel):
    """One release of the forwarder's held records, each by the route of the host that sent it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    capture: ModelHookCloudCaptureOverlay
    forward: ModelHookCloudForwardOverlay
    spool_dir: Path
    now: float


class ModelHookCloudReleaseResult(BaseModel):
    """What one release moved, and whether any forwarded host's route still sends."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    released: int = 0
    pruned: int = 0
    held: int = 0
    # Kept out of the dump: the dump is the tick outcome's three counts.
    sending: bool = Field(default=False, exclude=True)


class ModelHeldRecordStamp(BaseModel):
    """The two fields of a held lab record the release reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    host: str = ""
    emitted_at: datetime | None = None


__all__ = [
    "ModelHeldRecordStamp",
    "ModelHookCloudMachineRequest",
    "ModelHookCloudMachineSettings",
    "ModelHookCloudReleaseRequest",
    "ModelHookCloudReleaseResult",
    "ModelHookCloudStatusRequest",
    "ModelHookCloudStatusWritten",
]
