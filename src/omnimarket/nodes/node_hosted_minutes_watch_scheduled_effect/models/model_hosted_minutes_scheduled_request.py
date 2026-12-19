# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One scheduled run: the UTC day to check, yesterday when absent."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict


class ModelHostedMinutesScheduledRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date | None = None
