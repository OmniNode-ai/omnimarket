# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A harness run's token usage with cache read and cache write as their own fields."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

type TokenCount = Annotated[int, Field(strict=True, ge=0)]


class ModelHarnessUsageRequest(BaseModel):
    """The harness name and the raw usage block its final event carried."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    harness: str
    usage: dict[str, Any]


class ModelHarnessUsageReceipt(BaseModel):
    """The four counts are disjoint; the total is the sum of the counts the usage block reported.

    A cache count the block did not carry is ``None`` (UNKNOWN), never 0.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    input_tokens: TokenCount
    output_tokens: TokenCount
    cache_read_tokens: TokenCount | None = None
    cache_write_tokens: TokenCount | None = None
    total_tokens: TokenCount

    @model_validator(mode="after")
    def total_is_the_sum(self) -> ModelHarnessUsageReceipt:
        parts = (
            self.input_tokens
            + self.output_tokens
            + (self.cache_read_tokens or 0)
            + (self.cache_write_tokens or 0)
        )
        if self.total_tokens != parts:
            raise ValueError("total_tokens must equal the sum of the four counts")
        return self
