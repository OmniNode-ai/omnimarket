# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Failure counts and not-before times per journal record, fed from one cycle to the next."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelHookRecordAttempt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    failures: int = Field(ge=0)
    not_before: datetime


class ModelHookDrainAttemptState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attempts: dict[str, ModelHookRecordAttempt] = Field(default_factory=dict)
