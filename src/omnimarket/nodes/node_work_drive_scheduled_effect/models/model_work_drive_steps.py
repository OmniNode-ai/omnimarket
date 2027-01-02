# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The event of one due pass: the changes and the next step of each."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ModelWorkDriveStep(BaseModel):
    """One listed change and its next step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    number: int
    head: str | None
    reason: str
    owner: str
    due: bool
    obligation_id: str | None
    since: str | None
    writer: str | None


class ModelWorkDriveSteps(BaseModel):
    """The list one pass made; counts cover every answer, also those not listed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    made_at: datetime
    window_start: datetime
    counts: dict[str, int]
    changes: tuple[ModelWorkDriveStep, ...]
