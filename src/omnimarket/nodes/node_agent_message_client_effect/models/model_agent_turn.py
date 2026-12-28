# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One agent turn as the turn socket's process reads and answers it (OMN-28238)."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelAgentTurnRequest(BaseModel):
    """A prompt and the unit's fixed way to answer it: a command, or a chat endpoint with its model."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str
    command: tuple[str, ...] = ()
    chat_url: str = ""
    chat_model: str = ""
    timeout_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def _one_way_to_answer(self) -> Self:
        if bool(self.command) == bool(self.chat_url):
            raise ValueError("name a command or a chat url, one of the two")
        if self.chat_url and not self.chat_model:
            raise ValueError("a chat url names its model")
        return self


class ModelAgentTurnReply(BaseModel):
    """The one line the turn socket reads: the answer, or a typed cause and never any error text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    text: str = ""
    error: str = ""
