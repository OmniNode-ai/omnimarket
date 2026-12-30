# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and reading of a stated length limit."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelStatedLimitRequest(BaseModel):
    """The prompt whose length limits are read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str | None = None


class ModelStatedLimits(BaseModel):
    """The limit on the whole answer, ``None`` where the prompt states none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sentences: int | None = None
    words: int | None = None
