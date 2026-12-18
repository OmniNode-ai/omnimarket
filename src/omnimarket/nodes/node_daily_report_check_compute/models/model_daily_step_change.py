# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How one path step moved between yesterday's reading and today's."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelDailyStepChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    environment: str
    step: str
    yesterday: str
    today: str
    change: Literal["improved", "regressed", "same", "new", "dropped"]
