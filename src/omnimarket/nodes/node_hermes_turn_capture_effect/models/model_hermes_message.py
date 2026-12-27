# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One row of a Hermes session store."""

from pydantic import BaseModel, ConfigDict


class ModelHermesMessage(BaseModel):
    """The message columns that turn capture reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    role: str
    content: str | None
    tool_call_id: str | None
    tool_calls: str | None
    tool_name: str | None
    timestamp: float
