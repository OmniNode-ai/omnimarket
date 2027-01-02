# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the store of the price lists is asked and answers."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_provider_price_refresh_effect.models.model_provider_listed_price import (
    ModelProviderListedPrice,
)


class ModelProviderPriceStoreRequest(BaseModel):
    """Lists to write, by provider. Without one: when was each last read, up to ``read_at``?"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_at: datetime
    lists: dict[str, tuple[ModelProviderListedPrice, ...]] = Field(default_factory=dict)


class ModelProviderPriceStoreResult(BaseModel):
    """The time of the last read by provider, and why something was refused.

    A refused list stands under its provider's name, a refused question under ``database``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    newest_reads: dict[str, datetime] = Field(default_factory=dict)
    refused: dict[str, str] = Field(default_factory=dict)
