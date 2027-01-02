# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the provider price refresh works with in this process."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from omnimarket.handlers.handler_provider_price_lists import read_public_list
from omnimarket.handlers.routing.byok_model_listing import ModelByokModelListing
from omnimarket.nodes.node_provider_price_refresh_effect.handlers.handler_provider_price_store import (
    HandlerProviderPriceStore,
)
from omnimarket.nodes.node_provider_price_refresh_effect.protocols.protocol_provider_price_store import (
    ProtocolProviderPriceStore,
)

PROVIDER_PRICE_STORE: Final[ProtocolProviderPriceStore] = HandlerProviderPriceStore()
READ_PUBLIC_LIST: Final[Callable[[str], ModelByokModelListing]] = read_public_list
