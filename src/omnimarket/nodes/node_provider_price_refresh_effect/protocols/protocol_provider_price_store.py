# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the providers' price lists are kept."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_provider_price_refresh_effect.models import (
    ModelProviderPriceStoreRequest,
    ModelProviderPriceStoreResult,
)


@runtime_checkable
class ProtocolProviderPriceStore(Protocol):
    """Writes the lists that a request holds, or says when each was last read."""

    def handle(
        self, request: ModelProviderPriceStoreRequest
    ) -> ModelProviderPriceStoreResult:
        """Write the lists of ``request``, or date them when it holds none."""
