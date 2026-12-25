# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings record of how a budgeted dispatch runs its checks (OMN-21504)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelDodVerifyCheckExecution(BaseModel):
    """How many dod_evidence items run at once inside one dispatch budget."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_concurrency: int = Field(ge=1)


__all__: list[str] = ["ModelDodVerifyCheckExecution"]
