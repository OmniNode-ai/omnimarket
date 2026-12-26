# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One captured turn of an agent: what it was asked, what it answered, what it ran and which model served it."""

from __future__ import annotations

from typing import Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

SCHEMA_VERSION: Final[int] = 1


class ModelAgentTurnToolCall(BaseModel):
    """One tool call of a turn. ``result`` and ``success`` are None when the store holds no run of the call."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    arguments: str = Field(description="The call's arguments as a JSON string.")
    result: str | None = None
    success: bool | None = None


class ModelAgentTurnCaptured(BaseModel):
    """The payload published for one turn. Content is carried as the agent stored it, unredacted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = SCHEMA_VERSION
    agent_platform: str = Field(min_length=1, description="e.g. openjarvis, hermes")
    agent: str = Field(description="The agent name inside the platform; may be empty.")
    turn_id: str = Field(min_length=1, description="The platform's own id of the turn.")
    prompt: str
    reply: str
    tool_calls: tuple[ModelAgentTurnToolCall, ...] = ()
    model: str
    engine: str = ""
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None


__all__: list[str] = [
    "SCHEMA_VERSION",
    "ModelAgentTurnCaptured",
    "ModelAgentTurnToolCall",
]
