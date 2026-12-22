# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One step of the customer path on one environment, as the automatic checks read it on one day."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelDailyPathStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    environment: str = Field(min_length=1)
    step: str = Field(min_length=1)
    state: Literal["pass", "fail", "unread"]
