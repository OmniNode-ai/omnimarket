# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The value of the settings store row that stops agent messages: who stopped them, when and why."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelAgentMessagingStop(BaseModel):
    """What a refusal may repeat of the row. The row stops messages by being there, whether or not this parses."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    by: str = Field(..., pattern=r"^\P{C}+$", max_length=100)
    at: AwareDatetime
    reason: str = Field(..., pattern=r"^\P{C}+$", max_length=300)


__all__: list[str] = ["ModelAgentMessagingStop"]
