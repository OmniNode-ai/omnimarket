# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The kept model lists of the providers, and the prices in them (OMN-26688 AC20)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import SecretStr

from omnimarket.handlers.routing.byok_model_discovery import ModelByokModelDiscovery
from omnimarket.handlers.routing.byok_model_listing import ModelByokModelListing
from omnimarket.handlers.routing.byok_provider_backends import (
    ModelByokProviderBackend,
    ModelsDevPriceLookup,
)
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.models.provider_price_lists import (
    ModelPriceTable,
    ModelProviderPriceListsRequest,
    ModelProviderPriceListsResult,
)


@runtime_checkable
class ProtocolProviderPriceLists(Protocol):
    """Keeps the providers' own model lists, renews them, and prices a model from them."""

    def handle(
        self, request: ModelProviderPriceListsRequest
    ) -> ModelProviderPriceListsResult: ...

    def listing_path(self, provider: str, onex_home: Path) -> Path: ...

    def remember_provider_listing(
        self, listing: ModelByokModelListing, onex_home: Path | None = None
    ) -> None: ...

    def recalled_provider_listing(
        self, provider: str, onex_home: Path | None = None
    ) -> tuple[ModelByokModelListing, datetime] | None: ...

    def provider_listing_expired(
        self,
        provider: str,
        onex_home: Path | None = None,
        *,
        now: datetime | None = None,
    ) -> bool: ...

    def dated_source(self, source: str, fact: str, kept_at: datetime | None) -> str: ...

    def expired_words(self, gap: str, words: str, entry: ModelCatalogEntry) -> str: ...

    def live_model_price(
        self,
        backend_id: str | None,
        endpoint_url: str | None,
        model_name: str,
        *,
        models_dev_price: ModelsDevPriceLookup | None = None,
        table: ModelPriceTable | None = None,
    ) -> tuple[tuple[Decimal, Decimal], str, str | None] | None: ...

    async def prices_in_table(
        self, count: Callable[[Callable[..., float | None]], object], db: Any
    ) -> ModelPriceTable | None:
        """The rows of the cloud's price table that the run of ``count`` needs, or None."""

    def listed_as_paid(self, provider: str, model_id: str) -> bool: ...

    def list_and_remember_models(
        self, provider: str, api_key: str | SecretStr
    ) -> ModelByokModelListing: ...

    def discover_model_and_keep_list(
        self,
        backend: ModelByokProviderBackend,
        api_key: str,
        *,
        chosen: str | None = None,
    ) -> ModelByokModelDiscovery: ...
