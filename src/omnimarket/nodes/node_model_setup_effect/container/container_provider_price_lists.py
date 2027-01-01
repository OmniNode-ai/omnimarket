# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolProviderPriceLists`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_provider_price_lists import HandlerProviderPriceLists
from omnimarket.nodes.node_model_setup_effect.protocols.protocol_provider_price_lists import (
    ProtocolProviderPriceLists,
)

PROVIDER_PRICE_LISTS: Final[ProtocolProviderPriceLists] = HandlerProviderPriceLists()
