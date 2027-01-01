# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolAskAgainWithout`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_ask_again_without import (
    HandlerAskAgainWithout,
)
from omnimarket.nodes.node_llm_delegation_call_effect.protocols.protocol_ask_again_without import (
    ProtocolAskAgainWithout,
)

ASK_AGAIN_WITHOUT: Final[ProtocolAskAgainWithout] = HandlerAskAgainWithout()
