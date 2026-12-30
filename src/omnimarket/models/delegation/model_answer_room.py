# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a model server's window leaves for the answer to one prompt (OMN-23885)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelAnswerRoom(BaseModel):
    """The server's window, what the prompt takes of it, and the least answer that is worth it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_tokens: int = Field(..., description="Prompt and answer together, per place")
    prompt_tokens: int
    wrapper_tokens: int = Field(..., description="Kept for the request around the text")
    needed_tokens: int = Field(..., ge=1, description="The least answer to send for")

    @property
    def left(self) -> int:
        """Tokens left for the answer; below zero when the prompt alone does not fit."""
        return self.window_tokens - self.wrapper_tokens - self.prompt_tokens

    @property
    def enough(self) -> bool:
        return self.left >= self.needed_tokens

    def refusal(self) -> str:
        """Why the prompt is not sent, and what the person can do about it."""
        said = (
            f"the model server holds {self.window_tokens} tokens for a prompt and its "
            f"answer together, and this prompt of {self.prompt_tokens} tokens leaves "
        )
        said += (
            "no room for an answer"
            if self.left < 1
            else f"{self.left} for the answer, fewer than the {self.needed_tokens} it needs"
        )
        return (
            f"{said}; send a shorter prompt, or start the model server with a larger "
            "context window"
        )


__all__ = ["ModelAnswerRoom"]
