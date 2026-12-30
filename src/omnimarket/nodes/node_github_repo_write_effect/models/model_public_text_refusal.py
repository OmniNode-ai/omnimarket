# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``public_text_refusal`` block (OMN-26736)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRepoWritePublicText(BaseModel):
    """Which writes are read before they go out, and the words that are looked for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operations: tuple[str, ...] = Field(min_length=1)
    subjects: tuple[str, ...] = Field(min_length=1)
    open_words: tuple[str, ...] = Field(min_length=1)
