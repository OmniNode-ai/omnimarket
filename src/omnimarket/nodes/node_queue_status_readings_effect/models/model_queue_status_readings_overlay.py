# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay the queue-status readings effect reads: where it writes and what it reads."""

from __future__ import annotations

from pydantic import ConfigDict, Field

from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)


class ModelQueueStatusReadingsOverlay(ModelScheduleDeclaration):
    """Output directory, reader interpreter, windows and per-read bounds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    output_dir: str = Field(min_length=1)
    reader_python: str = Field(min_length=1)
    onex_command: str = Field(min_length=1)
    drain_window_hours: tuple[int, ...] = Field(min_length=1)
    delegation_window_hours: int = Field(ge=1)
    reader_timeout_seconds: int = Field(ge=1)
    liveness_timeout_seconds: int = Field(ge=1)
    liveness_topic: str = Field(min_length=1)
    liveness_limit: int = Field(ge=1)


__all__: list[str] = ["ModelQueueStatusReadingsOverlay"]
