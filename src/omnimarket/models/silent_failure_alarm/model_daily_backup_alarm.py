# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verdict on the newest daily-backup check row (OMN-26619)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelDailyBackupResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    alarm: bool
    state: Literal["BACKED", "UNBACKED", "UNKNOWN"]
    friction_cells: str = ""
    alert_text: str = ""
