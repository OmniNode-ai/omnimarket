# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which writer of the settings store the alarm watches, and how long a request may wait for it (OMN-24052)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelSettingsWaitOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # The seconds a record may wait before the lab-wide sender posts it.
    bound_s: int = Field(gt=0)
    # The declared bus lane the writer consumes on, and the event namespace and instance id its consumer group carries.
    bus_lane: str = Field(min_length=1)
    environment: str = Field(min_length=1)
    instance: str = Field(min_length=1)
    # The workspace root that holds the declaration of the bus lane.
    workspace_root: Path


__all__ = ["ModelSettingsWaitOptions"]
