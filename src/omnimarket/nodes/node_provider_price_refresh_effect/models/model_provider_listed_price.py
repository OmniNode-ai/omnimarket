# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One model as its provider's own list states it."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class ModelProviderListedPrice(BaseModel):
    """USD per 1M tokens and the sizes in tokens. None: the list does not state it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_id: str
    input_usd_per_million: Decimal | None = None
    output_usd_per_million: Decimal | None = None
    context_tokens: int | None = None
    max_output_tokens: int | None = None
