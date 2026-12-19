# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The five settings of the scheduled hosted minutes watch."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelHostedMinutesScheduledSettings(BaseModel):
    """Contract defaults, replaced key by key by the settings store's document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str = Field(min_length=1)
    run_interval_seconds: int = Field(gt=0)
    grace_seconds: int = Field(ge=0)
    org: str = Field(min_length=1)
    state_dir: Path
