# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One step of the customer path on one environment (OMN-26999).

Shared by the hourly check's facts step (which reads the steps the automatic checks wrote) and its goal check
(which scores them per environment, RULING 2026-12-11T15:50:46Z).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelPathStep(BaseModel):
    """One step of the customer path on one environment, as the automatic checks read it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: str = Field(min_length=1)
    step: str = Field(min_length=1)
    state: Literal["pass", "fail", "unread"]


__all__ = ["ModelPathStep"]
