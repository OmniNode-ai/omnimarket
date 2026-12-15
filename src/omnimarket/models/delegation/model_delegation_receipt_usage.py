# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation receipt usage: four token counts and one total, unknowns explicit."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

type TokenCount = Annotated[int, Field(strict=True, ge=0)] | Literal["UNKNOWN"]


class ModelDelegationReceiptUsageRequest(BaseModel):
    """One native usage block as the engine reported it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    engine: str
    usage: dict[str, Any]


class ModelDelegationReceiptUsage(BaseModel):
    """No missing measurement becomes a zero.

    Claude input_tokens excludes cache tokens, so the total adds all four.
    Codex cached_input_tokens is a subset of input_tokens, so cache_read is
    reported but never added to the total again.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    engine: str
    tokens_in: TokenCount = "UNKNOWN"
    tokens_out: TokenCount = "UNKNOWN"
    cache_read: TokenCount = "UNKNOWN"
    cache_write: TokenCount = "UNKNOWN"
    total_tokens: TokenCount = "UNKNOWN"

    def metrics(self) -> dict[str, TokenCount]:
        """The receipt metrics block, with the total taken from total_tokens."""
        return {
            "input_tokens": self.tokens_in,
            "output_tokens": self.tokens_out,
            "cache_read_tokens": self.cache_read,
            "cache_write_tokens": self.cache_write,
            "total_tokens": self.total_tokens,
        }
