# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The published front page as the effect read it, and the verdict on it (OMN-26662)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelFrontPageRequest(BaseModel):
    """``copy_text`` is ``None`` when the publisher's copy cannot be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    now: datetime
    publishes: bool
    copy_text: str | None
    max_age: timedelta
    ticket: str


class ModelFrontPageResult(BaseModel):
    """``row`` is this condition's row in the effect's table: name, alarm, cells, alert, category."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: Literal["UNCONFIGURED", "STALE", "FRESH"]
    row: tuple[str, bool, str, str, str]
    publishes: bool
