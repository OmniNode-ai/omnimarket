# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation receipt usage models with explicit unknowns."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

type UsageCount = Annotated[int, Field(strict=True, ge=0)] | Literal["UNKNOWN"]


class ModelDelegationReceiptUsageRequest(BaseModel):
    """Request carrying raw usage data from a harness."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    harness: Literal["claude", "codex"]
    usage: dict[str, object]


class ModelDelegationReceiptUsage(BaseModel):
    """Computed usage with explicit unknowns; no missing measurement becomes zero."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tokens_in: UsageCount
    tokens_out: UsageCount
    cache_read: UsageCount
    cache_write: UsageCount
    total_tokens: int
    total_complete: bool
