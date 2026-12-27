# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verdict on the commit pin a host runs its landing decision from (OMN-28075)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelDecisionPinResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    alarm: bool
    state: Literal["CURRENT", "BEHIND", "UNKNOWN"]
    friction_cells: str = ""
    alert_text: str = ""
