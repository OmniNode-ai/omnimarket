# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the chain cases of the contract put in place of the providers and the table."""

from __future__ import annotations

from omnimarket.handlers.chain_scenarios.doubles import BindingContext
from omnimarket.handlers.routing.byok_model_listing import (
    ModelByokListedModel,
    ModelByokModelListing,
)
from omnimarket.nodes.node_provider_price_refresh_effect.models import (
    ModelProviderPriceStoreRequest,
    ModelProviderPriceStoreResult,
)


class EmptyTable:
    """A table without rows that takes every list."""

    def __init__(self, _ctx: BindingContext) -> None:
        self.calls = 0

    def handle(
        self, request: ModelProviderPriceStoreRequest
    ) -> ModelProviderPriceStoreResult:
        self.calls += 1
        return ModelProviderPriceStoreResult()


class RefusingTable(EmptyTable):
    def handle(
        self, request: ModelProviderPriceStoreRequest
    ) -> ModelProviderPriceStoreResult:
        self.calls += 1
        return ModelProviderPriceStoreResult(refused={"database": "OperationalError"})


class ListingProviders:
    """Every provider lists one model."""

    def __init__(self, _ctx: BindingContext) -> None:
        self.calls = 0

    def __call__(self, provider: str) -> ModelByokModelListing:
        self.calls += 1
        return ModelByokModelListing(
            provider=provider,
            outcome="listed",
            models=(ModelByokListedModel(id="m", name="m", input_usd_per_million=1),),
        )


class UnreachableProviders(ListingProviders):
    def __call__(self, provider: str) -> ModelByokModelListing:
        self.calls += 1
        return ModelByokModelListing(provider=provider, outcome="inconclusive")
