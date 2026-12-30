# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The memory of a load read that got no answer: its settings record and one fetch (OMN-18925)."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field


class ModelLoadReadMemory(BaseModel):
    """The time a model server that gave no answer to a load read is not asked again."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unanswered_read_memory_seconds: float = Field(
        strict=True, gt=0, allow_inf_nan=False
    )


class ModelLoadScrapeRequest(BaseModel):
    """One load-read URL of a model server, and how to fetch it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(min_length=1)
    fetch: Callable[[str], str]


class ModelLoadScrape(BaseModel):
    """The body a load-read URL answered with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    body: str


__all__ = ["ModelLoadReadMemory", "ModelLoadScrape", "ModelLoadScrapeRequest"]
