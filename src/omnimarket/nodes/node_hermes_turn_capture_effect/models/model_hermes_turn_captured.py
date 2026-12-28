# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The published turn: prompt, reply, tool calls and model."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ModelHermesToolCall(BaseModel):
    """One tool call of a turn with the result the store holds for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    arguments: str
    result: str


class ModelHermesTurnCaptured(BaseModel):
    """One turn; ``event_id`` is stable for a session and prompt row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: UUID
    session_id: str
    host: str
    prompt_message_id: int
    last_message_id: int
    prompt: str
    reply: str
    tool_calls: tuple[ModelHermesToolCall, ...]
    model: str
    emitted_at: datetime
