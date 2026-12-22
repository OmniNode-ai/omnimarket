# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declaration, request and result of the daily disk verdict (OMN-28174)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelWatermarkHost,
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelDailyDiskVerdictDeclaration(_Frozen):
    """The contract's ``daily_verdict``: the day judged, the longest gap between readings, and the bound of one read."""

    window_hours: float = Field(gt=0)
    max_gap_minutes: float = Field(gt=0)
    read_timeout_seconds: float = Field(gt=0)


class ModelDailyDiskVerdictRequest(_Frozen):
    """Judge every host in ``hosts``; ``local_host`` is read from this filesystem, the others over ssh."""

    local_host: str = Field(min_length=1)
    hosts: tuple[ModelWatermarkHost, ...] = Field(min_length=1)
    declared: ModelDailyDiskVerdictDeclaration


class ModelDailyDiskHostVerdict(_Frozen):
    """One host: ``read`` is False when its file did not give a current reading of that host."""

    host_name: str
    read: bool
    reasons: tuple[str, ...] = ()


class ModelDailyDiskVerdict(_Frozen):
    """Green only when every declared host was read and none has a reason."""

    checked_at: str
    green: bool
    hosts: tuple[ModelDailyDiskHostVerdict, ...] = Field(min_length=1)
